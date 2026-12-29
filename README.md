# Plateforme décisionnelle et prédictive pour les programmes jeunesse (MJCC)

![SQL Server](https://img.shields.io/badge/SQL_Server-Data_Warehouse-red.svg)
![SSIS](https://img.shields.io/badge/SSIS-ETL-lightgrey.svg)
![SSAS](https://img.shields.io/badge/SSAS-Tabular-orange.svg)
![Power BI](https://img.shields.io/badge/Power_BI-Dashboard-yellow.svg)
![Python](https://img.shields.io/badge/Python-3.9+-blue.svg)
![scikit-learn](https://img.shields.io/badge/scikit--learn-Machine_Learning-green.svg)

Projet de stage réalisé au Ministère de la Jeunesse, de la Culture et de la Communication (Maroc). Il réunit dans un même entrepôt les données de deux plateformes destinées aux jeunes, *Pass Jeunes* et *Jam3iya*, puis les restitue dans un tableau de bord Power BI enrichi par trois modèles de Machine Learning.

Le projet répond à trois besoins :

- **suivre** l'usage du Pass Jeunes, le volontariat et la vie associative ;
- **repérer** les jeunes qui risquent d'abandonner leur pass ;
- **recommander** à chaque jeune des offres adaptées à son historique.

> **Données simulées.** Les bénéficiaires, opérations, associations et activités sont générés par des scripts Python : aucune donnée réelle de citoyen ne figure dans ce dépôt. Seul le catalogue des offres partenaires est réel.

## Sommaire

1. [Architecture](#architecture)
2. [Données sources](#données-sources)
3. [Data Warehouse](#data-warehouse)
4. [Tableau de bord](#tableau-de-bord)
5. [Modèles de Machine Learning](#modèles-de-machine-learning)
6. [Installation](#installation)
7. [Structure du dépôt](#structure-du-dépôt)
8. [Limites connues](#limites-connues)

## Architecture

```mermaid
flowchart LR
    A[(PassJeunesDB<br/>SQL Server)] --> C[(STAGING_MJCC)]
    B[(jam3iya_db<br/>MySQL)] --> C
    C --> D[(DWH_MJCC<br/>schéma en étoile)]
    D --> E[Cube SSAS Tabular]
    E --> F[Power BI]
    D --> G[Modèles Python]
    G -- scores --> D
```

| Couche | Outil | Rôle |
|---|---|---|
| Intégration | SSIS, ou script Python équivalent | Charge le staging, puis le Data Warehouse |
| Stockage | SQL Server | Data Warehouse `DWH_MJCC` en schéma en étoile |
| Modèle sémantique | SSAS Tabular | 10 tables, 15 relations, 23 mesures DAX |
| Machine Learning | Python (scikit-learn, XGBoost) | Écrit ses scores dans le Data Warehouse |
| Restitution | Power BI | Interroge le cube en DirectQuery |

## Données sources

| Base | Moteur | Contenu |
|---|---|---|
| `PassJeunesDB` | SQL Server | Bénéficiaires, offres, crédits annuels, opérations, volontariat Motatawi3 |
| `jam3iya_db` | MySQL | Maisons de jeunes, associations et leurs membres, activités, rapports, colonies de vacances |

Le numéro de CIN relie un même jeune entre les deux bases. Comme une clé étrangère est impossible entre deux moteurs différents, des déclencheurs MySQL contrôlent ce lien.

Le jeu de données compte 10 000 bénéficiaires, 48 348 opérations et 500 associations, sur la période 2021-2024.

## Data Warehouse

![Schéma en étoile du Data Warehouse](etl_dwh/screenshots/star%20schema%20DWH.png)

| Table de faits | Une ligne représente |
|---|---|
| `fait_operations` | une utilisation du Pass Jeunes |
| `fait_solde` | le crédit annuel d'un bénéficiaire pour une offre |
| `fait_motatawi3` | une inscription au volontariat |
| `fait_activites` | une activité associative, avec son bilan s'il existe |

Six dimensions les complètent : `dim_beneficiaire`, `dim_offre`, `dim_association`, `dim_maison_jeunes`, `dim_region` et `dim_temps`.

## Tableau de bord

Le rapport [`MJCC_Dashboard.pbix`](bi_dashboard/MJCC_Dashboard.pbix) comporte six pages :

| Page | Contenu |
|---|---|
| Synthèse Exécutive | Indicateurs clés, réductions par ville, évolution mensuelle |
| Opérations & Offres | Offres les plus utilisées, types d'avantages, usage du crédit |
| Volontariat Motatawi3 | Volontaires par domaine, niveau d'études et édition |
| Vie Associative & Maisons | Activités, participants, budgets alloués et consommés |
| Démographie & Inclusion | Âge, genre, handicap, répartition géographique |
| Intelligence Artificielle & ML | Risque d'abandon, segments, offres recommandées |

## Modèles de Machine Learning

Les trois modèles lisent le Data Warehouse et enregistrent leurs résultats dans `dbo.ml_score_beneficiaire`. Cette table est conservée d'un chargement à l'autre, et le cube est actualisé après chaque publication si SSAS est démarré.

> Ces résultats portent sur des données simulées. Ils valident la méthode, pas une performance en conditions réelles.

### Prédiction de l'abandon (churn)

Un jeune est considéré comme perdu s'il ne réalise aucune opération pendant six mois alors que son pass reste valide.

- **Apprentissage :** situation au 31 décembre 2023, 31 variables, cinq modèles comparés par validation croisée.
- **Test :** situation au 30 juin 2024, jamais utilisée à l'entraînement.
- **Modèle retenu :** régression logistique.

| Mesure sur le test | Valeur |
|---|---|
| AUC | 0,81 (0,78 avec la seule date de dernière opération) |
| F1 | 0,74 |
| Précision | 0,62 |
| Rappel | 0,91 |

Le seuil choisi privilégie le rappel : le modèle repère la plupart des abandons, au prix de fausses alertes.

![Comparaison des modèles de churn](ml_models/ML_Churn/01_model_comparison_v2.png)

### Segmentation des bénéficiaires

K-Means appliqué à 15 variables d'usage, avec K = 2 choisi par le score de silhouette (0,33). Les jeunes sans aucune opération forment un troisième segment, défini par règle.

| Segment | Part |
|---|---|
| Régulier | 56,3 % |
| Inactif | 22,6 % |
| Super-Actif | 21,1 % |

### Recommandation d'offres

Filtrage collaboratif entre offres (similarité cosinus), complété par les offres les plus populaires quand l'historique est insuffisant. Chaque jeune reçoit trois offres actives qu'il n'a pas encore utilisées. La pertinence de ces recommandations n'a pas encore été mesurée.

## Installation

### Prérequis

- SQL Server 2019 ou plus récent, avec SSAS en mode Tabular
- SQL Server Management Studio (SSMS), qui fournit aussi la bibliothèque TOM utilisée pour déployer et actualiser le cube
- ODBC Driver 17 for SQL Server
- Python 3.9 ou plus récent
- Power BI Desktop
- MySQL et Visual Studio (extension SSIS), uniquement pour exécuter les packages SSIS

Installez ensuite les dépendances Python :

```powershell
pip install -r requirements.txt
```

Toutes les commandes se lancent depuis la racine du dépôt.

### 1. Créer la base Pass Jeunes

Dans SSMS, exécutez [`passjeunes_db_v2.sql`](etl_dwh/db/Db%20queries/passjeunes_db_v2.sql), puis les scripts `01` à `05` de [`scripts_sql`](etl_dwh/db/source_data_sql/scripts_sql), dans l'ordre.

> Les scripts de création suppriment les tables existantes avant de les recréer.

### 2. Charger le Data Warehouse

**Avec Python (sans MySQL).** Le script crée le staging et le Data Warehouse, charge les données et contrôle le nombre de lignes. Il lit les données Jam3iya directement dans les scripts SQL du dépôt.

```powershell
python etl_dwh/execute_full_dwh_etl.py
```

**Avec SSIS.** Créez d'abord les bases :

1. dans SQL Server, exécutez `schema_staging.sql` et `schema_dwh_sqlserver.sql` ;
2. dans MySQL, exécutez `jam3iya_db_v2.sql`, puis `fk_validation_cin_trigger.sql` ;
3. toujours dans MySQL, exécutez les scripts `00`, puis `06` à `11`. Le script `00` doit passer avant le `08`, sinon les déclencheurs rejettent les membres reliés par leur CIN.

Lancez ensuite `00_Master_ETL.dtsx` depuis le projet [`ETL_MJCC`](etl_dwh/SSIS/ETL_MJCC).

### 3. Déployer le cube

```powershell
python etl_dwh/SSIS/SSAS_MJCC/deploy_model.py
```

Le compte du service SSAS doit pouvoir lire `DWH_MJCC`, et SQL Server Browser doit être démarré si l'instance est nommée. Le déploiement est aussi possible depuis Visual Studio.

### 4. Lancer les modèles

```powershell
python ml_models/ML_Churn/churn_prediction_v2.py
python ml_models/ML_Churn/integrate_churn_powerbi.py
python ml_models/ML_Segmentation/segmentation_beneficiaires.py
python ml_models/ML_Recommandation/recommandation_offres.py
```

Le premier script entraîne le modèle de churn, le deuxième calcule et publie les scores : respectez cet ordre.

### 5. Ouvrir le tableau de bord

Démarrez l'instance SSAS, ouvrez `bi_dashboard/MJCC_Dashboard.pbix`, puis cliquez sur **Refresh**.

### Configuration

Ces variables d'environnement sont facultatives :

| Variable | Valeur par défaut |
|---|---|
| `MJCC_SQL_SERVER` | `localhost` |
| `MJCC_DWH_DATABASE` (modèles ML seulement) | `DWH_MJCC` |
| `MJCC_ODBC_DRIVER` | `ODBC Driver 17 for SQL Server` |
| `MJCC_SSAS_SERVER` | `localhost\SSASTAB` |
| `MJCC_SSAS_DATABASE` | `SSAS_MJCC_PROD` |
| `MJCC_TOM_DLL` | recherche automatique de la bibliothèque TOM |

Pour générer un nouveau jeu de données, adaptez `config_sources.py`, puis lancez `python etl_dwh/db/source_data_sql/generate_source_data.py`. Les scripts SQL existants sont remplacés.

## Structure du dépôt

```text
├── bi_dashboard/            Rapport Power BI
├── etl_dwh/
│   ├── db/                  Schémas SQL, générateur et données simulées
│   ├── screenshots/         Captures des flux ETL et du schéma en étoile
│   ├── SSIS/                Projets SSIS (ETL_MJCC) et SSAS (SSAS_MJCC)
│   └── execute_full_dwh_etl.py
├── ml_models/
│   ├── ML_Churn/            Prédiction de l'abandon
│   ├── ML_Recommandation/   Recommandation d'offres
│   ├── ML_Segmentation/     Segmentation K-Means
│   └── ml_common.py         Connexion, écriture des scores, actualisation du cube
├── reference/               Catalogue réel des offres partenaires
└── scripts/                 Utilitaires
```

## Limites connues

- Les modèles doivent être réentraînés et réévalués avant tout usage sur des données réelles.
- Les chiffres actuels proviennent du chargement Python. La dernière version du package SSIS `Load_DWH` applique les mêmes règles, mais n'a pas encore été exécutée de bout en bout.
- Le chargement est complet à chaque exécution, sans mode incrémental.
- `fait_solde` s'analyse par année : une lecture par mois ou par jour n'a pas de sens pour les crédits.
- Le modèle ne comporte pas encore de sécurité par région, et les colonnes nominatives (CIN, nom, prénom) devront être masquées avant d'utiliser des données réelles (loi 09-08).
