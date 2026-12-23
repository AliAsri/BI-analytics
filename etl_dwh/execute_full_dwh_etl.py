"""
ETL Pipeline Execution Script.

Alternative Python au projet SSIS (etl_dwh/SSIS/ETL_MJCC) :
  1. (re)cree STAGING_MJCC et DWH_MJCC a partir des scripts de `etl_dwh/db/Db queries`
     (les tables sont supprimees puis recreees : le chargement est complet et rejouable) ;
  2. alimente le staging depuis PassJeunesDB (meme instance SQL Server) et depuis les
     scripts Jam3iya generes (`etl_dwh/db/source_data_sql/scripts_sql/06..11`) ;
  3. charge les dimensions puis les faits de DWH_MJCC ;
  4. controle que chaque table de faits a le meme nombre de lignes que sa source.

Toute erreur SQL interrompt le pipeline (aucune erreur n'est ignoree) et le chargement
staging -> DWH est execute dans une seule transaction : en cas d'echec, rien n'est valide.

Configuration (variables d'environnement, facultatives) :
  MJCC_SQL_SERVER  instance SQL Server   (defaut : localhost)
  MJCC_ODBC_DRIVER pilote ODBC           (defaut : ODBC Driver 17 for SQL Server)
"""

import os
import re
import sys
from pathlib import Path

import pyodbc

# Chemins resolus a partir de l'emplacement de ce fichier (etl_dwh/)
ETL_DIR = Path(__file__).resolve().parent
DB_QUERIES_DIR = ETL_DIR / "db" / "Db queries"
SCRIPTS_DIR = ETL_DIR / "db" / "source_data_sql" / "scripts_sql"

# Script genere -> (table MySQL d'origine, table staging)
JAM3IYA_TABLES = [
    ("06_jam3iya_maison_jeunes.sql", "maison_jeunes", "dbo.stg_jam3iya_maison_jeunes"),
    ("07_jam3iya_association.sql", "association", "dbo.stg_jam3iya_association"),
    ("08_jam3iya_personne_association.sql", "personne_association", "dbo.stg_jam3iya_personne_association"),
    ("09_jam3iya_colonie_vacances.sql", "colonie_vacances", "dbo.stg_jam3iya_colonie_vacances"),
    ("10_jam3iya_activite.sql", "activite", "dbo.stg_jam3iya_activite"),
    ("11_jam3iya_rapport_activite.sql", "rapport_activite", "dbo.stg_jam3iya_rapport_activite"),
]

PASSJEUNES_TABLES = [
    ("Beneficiaire", "dbo.stg_passjeunes_beneficiaire"),
    ("Offre", "dbo.stg_passjeunes_offre"),
    ("Solde", "dbo.stg_passjeunes_solde"),
    ("Operation", "dbo.stg_passjeunes_operation"),
    ("Motatawi3", "dbo.stg_passjeunes_motatawi3"),
]

# Separateur de lots T-SQL : une ligne contenant uniquement GO
GO_SEPARATOR = re.compile(r"^\s*GO\s*;?\s*$", re.IGNORECASE | re.MULTILINE)

# Une ligne de valeurs des scripts generes : "    (...)," ou "    (...);"
VALUES_ROW = re.compile(r"^\s*\((?P<body>.*)\)\s*(?P<end>[,;])\s*$")
INSERT_HEADER = re.compile(r"^INSERT INTO\s+(?P<table>\w+)\s*\((?P<cols>[^)]*)\)\s*VALUES\s*$", re.IGNORECASE)


def build_connection_string() -> str:
    """Connexion Windows (Trusted Connection) : aucun mot de passe dans le code."""
    server = os.environ.get("MJCC_SQL_SERVER", "localhost")
    driver = os.environ.get("MJCC_ODBC_DRIVER", "ODBC Driver 17 for SQL Server")
    return f"Driver={{{driver}}};Server={server};Database=master;Trusted_Connection=yes;"


def require_file(path: Path) -> Path:
    if not path.is_file():
        raise FileNotFoundError(f"Fichier introuvable : {path}")
    return path


def run_sql_script(cursor, path: Path) -> None:
    """Execute un script T-SQL lot par lot (separateur GO). Toute erreur est remontee."""
    sql_text = require_file(path).read_text(encoding="utf-8-sig")
    for i, batch in enumerate(GO_SEPARATOR.split(sql_text), start=1):
        if batch.strip():
            try:
                cursor.execute(batch)
                while cursor.nextset():
                    pass
            except pyodbc.Error as exc:
                raise RuntimeError(f"{path.name}, lot {i} : {exc}") from exc


def load_jam3iya_script(cursor, path: Path, src_table: str, stg_table: str) -> int:
    """
    Charge un script MySQL genere dans sa table staging.

    Les scripts n'ont pas de colonne `id` (AUTO_INCREMENT cote MySQL), alors que les
    tables staging en exigent une. On rejoue donc la numerotation MySQL : 1, 2, 3...
    dans l'ordre du fichier, ce qui preserve les references entre tables
    (association.maison_jeunes_id, activite.association_id, ...).
    """
    next_id = 1
    header = None
    rows: list[str] = []

    def flush() -> None:
        if rows:
            cursor.execute(f"INSERT INTO {stg_table} (id, {header}) VALUES\n" + ",\n".join(rows) + ";")
            rows.clear()

    for line_no, line in enumerate(require_file(path).read_text(encoding="utf-8-sig").splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped == ";" or stripped.startswith("--") or stripped.upper().startswith("USE "):
            continue
        m_header = INSERT_HEADER.match(stripped)
        if m_header:
            if m_header.group("table").lower() != src_table:
                raise ValueError(f"{path.name}:{line_no} : table inattendue {m_header.group('table')}")
            flush()
            header = m_header.group("cols").strip()
            continue
        m_row = VALUES_ROW.match(line)
        if not m_row or header is None:
            raise ValueError(f"{path.name}:{line_no} : ligne non reconnue")
        rows.append(f"({next_id}, {m_row.group('body')})")
        next_id += 1
        if m_row.group("end") == ";":
            flush()

    flush()
    return next_id - 1


# ---------------------------------------------------------------------------
#  Requetes de chargement DWH
# ---------------------------------------------------------------------------

def geo(col: str) -> str:
    """
    Libelle geographique sans accents ('Fès-Meknès' -> 'Fes-Meknes'). Le catalogue d'offres
    ecrit villes et regions avec accents, les beneficiaires sans : sans cette normalisation,
    une meme region existe deux fois dans dim_region. Le passage par la page de codes 1253
    remplace chaque lettre accentuee par sa lettre de base.
    """
    return (f"CAST(CAST({col} COLLATE SQL_Latin1_General_CP1253_CI_AI AS VARCHAR(100)) "
            "AS NVARCHAR(100)) COLLATE DATABASE_DEFAULT")


# 'National' n'est pas une region mais la portee d'une offre (conservee dans
# dim_offre.region_offre) : elle n'entre pas dans dim_region.
SQL_DIM_REGION = f"""
INSERT INTO dbo.dim_region (ville, region, zone_geo)
SELECT DISTINCT
    ville,
    region,
    CASE
        WHEN region IN (N'Tanger-Tetouan-Al Hoceima', N'Rabat-Sale-Kenitra', N'Fes-Meknes', N'Oriental') THEN N'Nord'
        WHEN region IN (N'Casablanca-Settat', N'Marrakech-Safi', N'Beni Mellal-Khenifra', N'Draa-Tafilalet') THEN N'Centre'
        WHEN region IN (N'Souss-Massa', N'Guelmim-Oued Noun') THEN N'Sud'
        WHEN region IN (N'Laayoune-Sakia El Hamra', N'Dakhla-Oued Ed-Dahab') THEN N'Sahara'
        ELSE N'Autre'
    END AS zone_geo
FROM (
    SELECT {geo('ville')} AS ville, {geo('region')} AS region
    FROM STAGING_MJCC.dbo.stg_passjeunes_beneficiaire WHERE ville IS NOT NULL AND region IS NOT NULL
    UNION
    SELECT {geo('ville')} AS ville, {geo('region')} AS region
    FROM STAGING_MJCC.dbo.stg_jam3iya_maison_jeunes WHERE ville IS NOT NULL AND region IS NOT NULL
    UNION
    SELECT {geo('ville')} AS ville, {geo('region')} AS region
    FROM STAGING_MJCC.dbo.stg_passjeunes_offre WHERE ville IS NOT NULL AND region IS NOT NULL
) AS v
WHERE region <> N'National';
"""

SQL_DIM_BENEFICIAIRE = """
INSERT INTO dbo.dim_beneficiaire (
    source_id, cin, nom, prenom, genre, date_naissance,
    nationalite, type_statut, en_situation_handicap, statut_pass,
    tranche_age, date_inscription, est_membre_association
)
SELECT
    b.id AS source_id,
    b.cin,
    b.nom,
    b.prenom,
    b.genre,
    b.date_naissance,
    b.nationalite,
    b.type_statut,
    b.en_situation_handicap,
    b.statut_pass,
    CASE
        WHEN a.age <= 18 THEN N'16-18'
        WHEN a.age <= 22 THEN N'19-22'
        WHEN a.age <= 25 THEN N'23-25'
        WHEN a.age <= 30 THEN N'26-30'
        ELSE N'+30'
    END AS tranche_age,
    b.date_inscription,
    CAST(CASE WHEN EXISTS (
        SELECT 1 FROM STAGING_MJCC.dbo.stg_jam3iya_personne_association p
        WHERE p.jeune_cin = b.cin AND p.statut = 'Actif'
    ) THEN 1 ELSE 0 END AS BIT) AS est_membre_association
FROM STAGING_MJCC.dbo.stg_passjeunes_beneficiaire b
-- Age revolu a la date des dernieres donnees (derniere operation), et non au jour du chargement.
CROSS JOIN (SELECT CAST(MAX(date_operation) AS DATE) AS date_ref FROM STAGING_MJCC.dbo.stg_passjeunes_operation) d
CROSS APPLY (
    SELECT DATEDIFF(YEAR, b.date_naissance, d.date_ref)
         - CASE WHEN DATEADD(YEAR, DATEDIFF(YEAR, b.date_naissance, d.date_ref), b.date_naissance) > d.date_ref
                THEN 1 ELSE 0 END AS age
) a;
"""

SQL_DIM_OFFRE = f"""
INSERT INTO dbo.dim_offre (
    source_id, nom_partenaire, secteur, categorie, nom_offre,
    description, conditions, type_avantage, valeur_avantage, unite_avantage,
    tarif_pass_jeunes, tarif_public, montant_a_debiter, montant_a_payer,
    solde_initial, solde_mensuel, ville_offre, region_offre, actif
)
SELECT
    id AS source_id,
    ISNULL(nom_partenaire, N'Non precise') AS nom_partenaire,
    categorie AS secteur,
    categorie,
    nom_offre,
    description,
    conditions,
    type_avantage,
    valeur_avantage,
    unite_avantage,
    tarif_pass_jeunes,
    tarif_public,
    montant_a_debiter,
    montant_a_payer,
    solde_initial,
    solde_mensuel,
    {geo('ville')} AS ville_offre,
    {geo('region')} AS region_offre,
    actif
FROM STAGING_MJCC.dbo.stg_passjeunes_offre;
"""

SQL_DIM_ASSOCIATION = """
INSERT INTO dbo.dim_association (
    source_id, nom, type, domaine_activite, statut, nb_membres, date_creation
)
SELECT
    id AS source_id, nom, type, domaine_activite, statut, nb_membres, date_creation
FROM STAGING_MJCC.dbo.stg_jam3iya_association;
"""

SQL_DIM_MAISON = """
INSERT INTO dbo.dim_maison_jeunes (
    source_id, nom, capacite_accueil, statut, date_ouverture
)
SELECT
    id AS source_id, nom, capacite_accueil, statut, date_ouverture
FROM STAGING_MJCC.dbo.stg_jam3iya_maison_jeunes;
"""

# dim_region est au grain (ville, region) : chaque fait doit pointer vers UNE seule ligne.
# Les OUTER APPLY ... TOP 1 garantissent une ligne de fait par ligne source (pas de fan-out).

SQL_FAIT_OPERATIONS = f"""
INSERT INTO dbo.fait_operations (
    source_id, temps_id, region_id, beneficiaire_id, offre_id, montant_reduction, nb_operations
)
SELECT
    o.id AS source_id,
    ISNULL(t.temps_id, 20210101) AS temps_id,
    ISNULL(r.region_id, (SELECT MIN(region_id) FROM dbo.dim_region)) AS region_id,
    b.beneficiaire_id,
    f.offre_id,
    o.montant_reduction,
    1 AS nb_operations
FROM STAGING_MJCC.dbo.stg_passjeunes_operation o
JOIN dbo.dim_beneficiaire b ON b.source_id = o.beneficiaire_id
JOIN dbo.dim_offre f ON f.source_id = o.offre_id
LEFT JOIN STAGING_MJCC.dbo.stg_passjeunes_beneficiaire sb ON sb.id = o.beneficiaire_id
LEFT JOIN dbo.dim_temps t ON t.date_complete = CAST(o.date_operation AS DATE)
-- Region de l'offre ; pour une offre nationale, region du beneficiaire qui l'utilise.
OUTER APPLY (
    SELECT TOP 1 dr.region_id
    FROM dbo.dim_region dr
    WHERE dr.ville = {geo('o.ville')}
    ORDER BY CASE WHEN dr.region = f.region_offre THEN 0
                  WHEN dr.region = {geo('sb.region')} THEN 1
                  ELSE 2 END, dr.region_id
) r;
"""

SQL_FAIT_SOLDE = """
INSERT INTO dbo.fait_solde (
    source_id, temps_id, beneficiaire_id, offre_id, annee, credit_initial, credit_restant
)
SELECT
    s.id AS source_id,
    ISNULL(t.temps_id, 20210101) AS temps_id,
    b.beneficiaire_id,
    f.offre_id,
    s.annee,
    s.credit_initial,
    s.credit_restant
FROM STAGING_MJCC.dbo.stg_passjeunes_solde s
JOIN dbo.dim_beneficiaire b ON b.source_id = s.beneficiaire_id
JOIN dbo.dim_offre f ON f.source_id = s.offre_id
LEFT JOIN dbo.dim_temps t ON t.date_complete = CAST(s.date_renouvellement AS DATE);
"""

SQL_FAIT_ACTIVITES = f"""
INSERT INTO dbo.fait_activites (
    source_id, temps_id, region_id, association_id, maison_id,
    type_activite, statut, budget, nb_participants, taux_satisfaction, budget_consomme, duree_jours
)
SELECT
    a.id AS source_id,
    ISNULL(t.temps_id, 20210101) AS temps_id,
    ISNULL(r.region_id, (SELECT MIN(region_id) FROM dbo.dim_region)) AS region_id,
    assoc.association_id,
    m.maison_id,
    a.type_activite,
    a.statut,
    a.budget,
    rap.nb_participants,
    rap.taux_satisfaction,
    rap.budget_consomme,
    ISNULL(DATEDIFF(DAY, a.date_debut, a.date_fin), 1) AS duree_jours
FROM STAGING_MJCC.dbo.stg_jam3iya_activite a
JOIN dbo.dim_association assoc ON assoc.source_id = a.association_id
JOIN dbo.dim_maison_jeunes m ON m.source_id = a.maison_jeunes_id
-- activite_id n'est pas unique dans rapport_activite : on garde le dernier rapport envoye.
-- Sans rapport, les mesures restent NULL (inconnues) : un 0 fausserait la satisfaction
-- moyenne et le taux de consommation du budget.
OUTER APPLY (
    SELECT TOP 1 ra.nb_participants, ra.taux_satisfaction, ra.budget_consomme
    FROM STAGING_MJCC.dbo.stg_jam3iya_rapport_activite ra
    WHERE ra.activite_id = a.id
    ORDER BY ra.date_envoi DESC, ra.id DESC
) rap
LEFT JOIN STAGING_MJCC.dbo.stg_jam3iya_maison_jeunes stg_m ON stg_m.id = a.maison_jeunes_id
LEFT JOIN dbo.dim_temps t ON t.date_complete = CAST(a.date_debut AS DATE)
LEFT JOIN dbo.dim_region r ON r.ville = {geo('stg_m.ville')} AND r.region = {geo('stg_m.region')};
"""

SQL_FAIT_MOTATAWI3 = f"""
INSERT INTO dbo.fait_motatawi3 (
    source_id, temps_id, region_id, beneficiaire_id,
    edition, domaine_volontariat, niveau_etudes, statut_dossier, statut
)
SELECT
    m.id AS source_id,
    ISNULL(t.temps_id, 20210101) AS temps_id,
    ISNULL(r.region_id, (SELECT MIN(region_id) FROM dbo.dim_region)) AS region_id,
    b.beneficiaire_id,
    m.edition,
    m.domaine_volontariat,
    m.niveau_etudes,
    m.statut_dossier,
    m.statut
FROM STAGING_MJCC.dbo.stg_passjeunes_motatawi3 m
JOIN dbo.dim_beneficiaire b ON b.source_id = m.beneficiaire_id
LEFT JOIN STAGING_MJCC.dbo.stg_passjeunes_beneficiaire sb ON sb.id = m.beneficiaire_id
LEFT JOIN dbo.dim_temps t ON t.date_complete = CAST(m.date_inscription AS DATE)
-- La source ne donne que la region : on prend la ville du beneficiaire dans cette region.
OUTER APPLY (
    SELECT TOP 1 dr.region_id
    FROM dbo.dim_region dr
    WHERE dr.region = {geo('m.region')}
    ORDER BY CASE WHEN dr.ville = {geo('sb.ville')} THEN 0 ELSE 1 END, dr.region_id
) r;
"""

DWH_STEPS = [
    ("dim_region", SQL_DIM_REGION),
    ("dim_beneficiaire", SQL_DIM_BENEFICIAIRE),
    ("dim_offre", SQL_DIM_OFFRE),
    ("dim_association", SQL_DIM_ASSOCIATION),
    ("dim_maison_jeunes", SQL_DIM_MAISON),
    ("fait_operations", SQL_FAIT_OPERATIONS),
    ("fait_solde", SQL_FAIT_SOLDE),
    ("fait_activites", SQL_FAIT_ACTIVITES),
    ("fait_motatawi3", SQL_FAIT_MOTATAWI3),
]

# Chaque fait doit avoir exactement une ligne par ligne source rattachee a ses dimensions.
FACT_CHECKS = [
    ("fait_operations", """
        SELECT COUNT(*) FROM STAGING_MJCC.dbo.stg_passjeunes_operation o
        WHERE EXISTS (SELECT 1 FROM dbo.dim_beneficiaire b WHERE b.source_id = o.beneficiaire_id)
          AND EXISTS (SELECT 1 FROM dbo.dim_offre f WHERE f.source_id = o.offre_id)"""),
    ("fait_solde", """
        SELECT COUNT(*) FROM STAGING_MJCC.dbo.stg_passjeunes_solde s
        WHERE EXISTS (SELECT 1 FROM dbo.dim_beneficiaire b WHERE b.source_id = s.beneficiaire_id)
          AND EXISTS (SELECT 1 FROM dbo.dim_offre f WHERE f.source_id = s.offre_id)"""),
    ("fait_activites", """
        SELECT COUNT(*) FROM STAGING_MJCC.dbo.stg_jam3iya_activite a
        WHERE EXISTS (SELECT 1 FROM dbo.dim_association x WHERE x.source_id = a.association_id)
          AND EXISTS (SELECT 1 FROM dbo.dim_maison_jeunes y WHERE y.source_id = a.maison_jeunes_id)"""),
    ("fait_motatawi3", """
        SELECT COUNT(*) FROM STAGING_MJCC.dbo.stg_passjeunes_motatawi3 m
        WHERE EXISTS (SELECT 1 FROM dbo.dim_beneficiaire b WHERE b.source_id = m.beneficiaire_id)"""),
]


def main() -> int:
    conn = pyodbc.connect(build_connection_string(), autocommit=True)
    cursor = conn.cursor()

    print("=" * 60)
    print("  EXECUTING AUTOMATED PIPELINE: STAGING -> DWH")
    print("=" * 60)

    # Etape 1 : schemas (DDL hors transaction : CREATE DATABASE l'interdit).
    # Les deux scripts suppriment puis recreent leurs tables : le chargement repart de zero
    # (staging vide, IDENTITY reinitialisees) et dim_temps est remplie par le script DWH.
    run_sql_script(cursor, DB_QUERIES_DIR / "schema_staging.sql")
    print("  [OK] STAGING_MJCC schema created/reset.")
    run_sql_script(cursor, DB_QUERIES_DIR / "schema_dwh_sqlserver.sql")
    print("  [OK] DWH_MJCC schema & dim_temps created/reset.")

    # Etapes 2 a 5 : une seule transaction.
    conn.autocommit = False
    try:
        cursor.execute("USE STAGING_MJCC;")
        for src_table, stg_table in PASSJEUNES_TABLES:
            cursor.execute(f"TRUNCATE TABLE {stg_table};")
            cursor.execute(f"INSERT INTO {stg_table} SELECT * FROM PassJeunesDB.dbo.{src_table};")
            print(f"  [OK] {stg_table}: {cursor.rowcount} lignes (PassJeunesDB).")

        for fname, src_table, stg_table in JAM3IYA_TABLES:
            cursor.execute(f"TRUNCATE TABLE {stg_table};")
            n = load_jam3iya_script(cursor, SCRIPTS_DIR / fname, src_table, stg_table)
            print(f"  [OK] {stg_table}: {n} lignes (Jam3iya).")

        cursor.execute("USE DWH_MJCC;")
        for table, sql in DWH_STEPS:
            cursor.execute(sql)
            print(f"  [OK] DWH: {table}: {cursor.rowcount} lignes.")

        errors = []
        for table, expected_sql in FACT_CHECKS:
            expected = cursor.execute(expected_sql).fetchval()
            loaded = cursor.execute(f"SELECT COUNT(*) FROM dbo.{table};").fetchval()
            status = "OK" if expected == loaded else "ECART"
            print(f"  [{status}] {table}: {loaded} lignes chargees / {expected} attendues.")
            if expected != loaded:
                errors.append(table)
        if errors:
            raise RuntimeError(f"Nombre de lignes incoherent dans : {', '.join(errors)}")

        conn.commit()
    except Exception:
        conn.rollback()
        print("\n  [ECHEC] Transaction annulee : aucune donnee staging/DWH n'a ete validee.")
        raise
    finally:
        conn.close()

    print("\n" + "=" * 60)
    print("  PIPELINE ETL TERMINE AVEC SUCCES !")
    print("  Toutes les tables de STAGING_MJCC et DWH_MJCC sont chargees.")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
