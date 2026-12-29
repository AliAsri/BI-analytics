# Plateforme décisionnelle pour les programmes jeunesse (MJCC)

Projet de stage au Ministère de la Jeunesse, de la Culture et de la Communication (Maroc). Il réunit les données des plateformes *Pass Jeunes* et *Jam3iya* dans un Data Warehouse, un tableau de bord Power BI et trois modèles de Machine Learning.

Il répond à trois besoins :

- **suivre** l'usage du Pass Jeunes, le volontariat et la vie associative ;
- **repérer** les jeunes qui risquent d'abandonner leur pass ;
- **recommander** à chaque jeune des offres adaptées à son historique.

> **Données simulées** : 10 000 bénéficiaires et 48 348 opérations générés par script (2021-2024), aucune donnée réelle de citoyen. Seul le catalogue des offres partenaires est réel.

## Architecture

```mermaid
flowchart LR
    A[(PassJeunesDB<br/>SQL Server)] --> C[(Staging)]
    B[(jam3iya_db<br/>MySQL)] --> C
    C --> D[(Data Warehouse)]
    D --> E[Cube SSAS]
    E --> F[Power BI]
    D <--> G[Modèles Python]
```

Les deux bases sont reliées par le numéro de CIN. Les modèles Python lisent le Data Warehouse et y enregistrent leurs scores, que le cube transmet à Power BI.

## Data Warehouse

Schéma en étoile de 6 dimensions (bénéficiaire, offre, association, maison de jeunes, région, temps) et 4 tables de faits :

| Table | Une ligne représente |
|---|---|
| `fait_operations` | une utilisation du Pass Jeunes |
| `fait_solde` | le crédit annuel d'un bénéficiaire pour une offre |
| `fait_motatawi3` | une inscription au volontariat |
| `fait_activites` | une activité associative |

![Schéma en étoile](etl_dwh/screenshots/star%20schema%20DWH.png)

## Tableau de bord

Six pages Power BI : Synthèse Exécutive, Opérations & Offres, Volontariat Motatawi3, Vie Associative & Maisons, Démographie & Inclusion, Intelligence Artificielle & ML.

## Modèles de Machine Learning

| Modèle | Méthode | Résultat (données simulées) |
|---|---|---|
| Abandon du pass (churn) | Régression logistique | AUC 0,81, rappel 0,91, précision 0,62 |
| Segmentation | K-Means | Régulier 56 %, Inactif 23 % (défini par règle), Super-Actif 21 % |
| Recommandation | Filtrage collaboratif | 3 offres par jeune, pertinence non mesurée |

Le modèle de churn prédit l'absence d'opération pendant six mois. Il est entraîné sur la situation de fin 2023 et testé sur celle de mi-2024.

![Comparaison des modèles de churn](ml_models/ML_Churn/01_model_comparison_v2.png)

## Installation

Prérequis : SQL Server 2019+ avec SSAS Tabular, SSMS, ODBC Driver 17, Python 3.9+, Power BI Desktop.

1. Dans SSMS, exécutez [`passjeunes_db_v2.sql`](etl_dwh/db/Db%20queries/passjeunes_db_v2.sql), puis les scripts `01` à `05` de [`scripts_sql`](etl_dwh/db/source_data_sql/scripts_sql). Les tables existantes sont supprimées.
2. Depuis la racine du dépôt, lancez :

```powershell
pip install -r requirements.txt
python etl_dwh/execute_full_dwh_etl.py
python etl_dwh/SSIS/SSAS_MJCC/deploy_model.py
python ml_models/ML_Churn/churn_prediction_v2.py
python ml_models/ML_Churn/integrate_churn_powerbi.py
python ml_models/ML_Segmentation/segmentation_beneficiaires.py
python ml_models/ML_Recommandation/recommandation_offres.py
```

3. Ouvrez [`MJCC_Dashboard.pbix`](bi_dashboard/MJCC_Dashboard.pbix) et cliquez sur **Refresh**.

Le compte du service SSAS doit pouvoir lire `DWH_MJCC`. Instances par défaut : `localhost` et `localhost\SSASTAB`, modifiables avec `MJCC_SQL_SERVER` et `MJCC_SSAS_SERVER`.

Le projet [SSIS](etl_dwh/SSIS/ETL_MJCC) est l'alternative au script Python de chargement. Il demande MySQL et Visual Studio.

## Structure du dépôt

```text
├── bi_dashboard/   Rapport Power BI
├── etl_dwh/        Schémas SQL, données simulées, projets SSIS et SSAS
├── ml_models/      Churn, segmentation, recommandation
├── reference/      Catalogue réel des offres partenaires
└── scripts/        Utilitaires
```

## Limites connues

- Les modèles sont à réentraîner et à réévaluer avant tout usage sur des données réelles.
- La dernière version du package SSIS `Load_DWH` n'a pas encore été exécutée de bout en bout.
- Les colonnes nominatives devront être masquées avant d'utiliser des données réelles (loi 09-08).
