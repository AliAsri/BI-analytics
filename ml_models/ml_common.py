"""
Outils communs aux modeles ML du projet MJCC.

  - connexion au DWH (configurable par variables d'environnement) ;
  - ecriture des resultats dans DWH_MJCC.dbo.ml_score_beneficiaire (table que l'ETL
    ne vide pas, cle = identifiant source du beneficiaire) ;
  - rafraichissement du cube SSAS. Les colonnes et mesures ML sont definies dans
    etl_dwh/SSIS/SSAS_MJCC/SSAS_MJCC/Model.bim : ce module ne modifie plus le modele,
    il demande seulement un traitement (Process Full).

Variables d'environnement (facultatives) :
  MJCC_SQL_SERVER   instance SQL Server            (defaut : localhost)
  MJCC_DWH_DATABASE base du DWH                    (defaut : DWH_MJCC)
  MJCC_ODBC_DRIVER  pilote ODBC                    (defaut : ODBC Driver 17 for SQL Server)
  MJCC_SSAS_SERVER  instance SSAS Tabular          (defaut : localhost\\SSASTAB)
  MJCC_SSAS_DATABASE base SSAS                     (defaut : SSAS_MJCC_PROD)
  MJCC_TOM_DLL      chemin de Microsoft.AnalysisServices.Tabular.dll
                    (defaut : recherche dans les installations SSMS)
"""

import glob
import os
import subprocess
from pathlib import Path

import pandas as pd

ML_TABLE = "dbo.ml_score_beneficiaire"


def dwh_connection_string() -> str:
    server = os.environ.get("MJCC_SQL_SERVER", "localhost")
    database = os.environ.get("MJCC_DWH_DATABASE", "DWH_MJCC")
    driver = os.environ.get("MJCC_ODBC_DRIVER", "ODBC Driver 17 for SQL Server")
    # UseFMTONLY : sans cette option, le pilote ne connait pas le type des colonnes d'une table
    # temporaire (#ml_stage) et envoie les decimaux en texte ; une valeur comme 1e-04 est alors
    # refusee ("Error converting data type varchar to numeric").
    return (f"Driver={{{driver}}};Server={server};Database={database};"
            "Trusted_Connection=yes;UseFMTONLY=Yes;")


def connect(autocommit: bool = False):
    import pyodbc  # import tardif : les fonctions de calcul restent testables sans pilote ODBC
    return pyodbc.connect(dwh_connection_string(), autocommit=autocommit)


def read_sql(query: str) -> pd.DataFrame:
    conn = connect()
    try:
        cursor = conn.cursor()
        cursor.execute(query)
        columns = [c[0] for c in cursor.description]
        return pd.DataFrame.from_records([tuple(r) for r in cursor.fetchall()], columns=columns)
    finally:
        conn.close()


def upsert_ml_scores(df: pd.DataFrame, columns: list[str], clear_missing: bool = False) -> int:
    """
    Ecrit `columns` de `df` dans ml_score_beneficiaire (MERGE sur beneficiaire_source_id),
    en une seule transaction : soit tout est ecrit, soit rien. Les colonnes des autres
    modeles ne sont pas touchees. `df` doit contenir `beneficiaire_source_id`.
    clear_missing=True : dans la meme transaction, met a NULL `columns` pour les
    beneficiaires absents de `df` (anciens scores qui ne sont plus valides).
    """
    if df.empty and not clear_missing:
        return 0
    allowed = {"churn_probability", "churn_predicted", "churn_risk_segment", "churn_date_score",
               "churn_modele", "segment_beneficiaire", "segment_date_calcul",
               "recommandation_offre_1", "recommandation_offre_2", "recommandation_offre_3",
               "secteur_recommande", "recommandation_date"}
    unknown = set(columns) - allowed
    if unknown:
        raise ValueError(f"Colonnes inconnues pour {ML_TABLE} : {sorted(unknown)}")

    conn = connect(autocommit=False)
    try:
        cursor = conn.cursor()
        cursor.execute(f"SELECT TOP 0 beneficiaire_source_id, {', '.join(columns)} INTO #ml_stage FROM {ML_TABLE};")
        cursor.fast_executemany = True
        rows = [tuple(None if pd.isna(v) else (v.item() if hasattr(v, "item") else v) for v in rec)
                for rec in df[["beneficiaire_source_id", *columns]].itertuples(index=False, name=None)]
        placeholders = ", ".join("?" for _ in range(len(columns) + 1))
        if rows:
            cursor.executemany(f"INSERT INTO #ml_stage VALUES ({placeholders});", rows)
        set_clause = ", ".join(f"t.{c} = s.{c}" for c in columns)
        cursor.execute(f"""
            MERGE {ML_TABLE} AS t
            USING #ml_stage AS s ON t.beneficiaire_source_id = s.beneficiaire_source_id
            WHEN MATCHED THEN UPDATE SET {set_clause}
            WHEN NOT MATCHED THEN INSERT (beneficiaire_source_id, {', '.join(columns)})
                 VALUES (s.beneficiaire_source_id, {', '.join('s.' + c for c in columns)});
        """)
        if clear_missing:
            cursor.execute(f"""
                UPDATE t SET {', '.join(f't.{c} = NULL' for c in columns)}
                FROM {ML_TABLE} AS t
                WHERE NOT EXISTS (SELECT 1 FROM #ml_stage AS s
                                  WHERE s.beneficiaire_source_id = t.beneficiaire_source_id);
            """)
        conn.commit()
        return len(rows)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _find_tom_dll():
    explicit = os.environ.get("MJCC_TOM_DLL")
    if explicit:
        return explicit if Path(explicit).is_file() else None
    patterns = [
        r"C:\Program Files\Microsoft SQL Server Management Studio *\Release\Common7\IDE\Microsoft.AnalysisServices.Tabular.dll",
        r"C:\Program Files*\Microsoft SQL Server Management Studio *\Common7\IDE\Microsoft.AnalysisServices.Tabular.dll",
        r"C:\Program Files*\Microsoft SQL Server\*\SDK\Assemblies\Microsoft.AnalysisServices.Tabular.dll",
    ]
    for pattern in patterns:
        found = sorted(glob.glob(pattern))
        if found:
            return found[-1]
    return None


def refresh_ssas() -> bool:
    """Demande un Process Full du cube. Renvoie False (sans lever) si SSAS est indisponible."""
    dll = _find_tom_dll()
    if not dll:
        print("  [SSAS] Microsoft.AnalysisServices.Tabular.dll introuvable (definir MJCC_TOM_DLL) :"
              " cube non rafraichi. Les scores sont bien dans le DWH.")
        return False
    server = os.environ.get("MJCC_SSAS_SERVER", r"localhost\SSASTAB")
    database = os.environ.get("MJCC_SSAS_DATABASE", "SSAS_MJCC_PROD")
    script = f"""
$ErrorActionPreference = 'Stop'
Add-Type -Path '{dll}'
$server = New-Object Microsoft.AnalysisServices.Tabular.Server
$server.Connect('{server}')
try {{
    $db = $server.Databases.FindByName('{database}')
    if ($null -eq $db) {{ throw "Base SSAS '{database}' introuvable sur '{server}'" }}
    $db.Model.RequestRefresh([Microsoft.AnalysisServices.Tabular.RefreshType]::Full)
    $db.Model.SaveChanges() | Out-Null
    Write-Host 'Process Full OK'
}} finally {{
    $server.Disconnect()
}}
"""
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True)
    if result.returncode != 0:
        print(f"  [SSAS] Echec du rafraichissement : {result.stderr.strip() or result.stdout.strip()}")
        return False
    print(f"  [SSAS] {result.stdout.strip()}")
    return True
