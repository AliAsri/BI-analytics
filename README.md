# 🏛️ Data Intelligence & Machine Learning — Ministère de la Jeunesse (MJCC)

![Python](https://img.shields.io/badge/Python-3.9+-blue.svg)
![Power BI](https://img.shields.io/badge/Power_BI-Dashboard-yellow.svg)
![SQL Server](https://img.shields.io/badge/SQL_Server-Data_Warehouse-red.svg)
![SSIS](https://img.shields.io/badge/SSIS-ETL_Pipeline-lightgrey.svg)
![SSAS](https://img.shields.io/badge/SSAS-Tabular_Model-orange.svg)
![Machine Learning](https://img.shields.io/badge/Machine_Learning-Scikit_Learn-green.svg)


---

## 📑 Table des Matières
1. [Contexte et Enjeux](#-contexte-et-enjeux)
2. [Architecture Technique](#-architecture-technique)
3. [Sources de Données](#-sources-de-données)
4. [Data Warehouse & BI](#-data-warehouse--bi)
5. [Modèles de Machine Learning](#-modèles-de-machine-learning)
6. [Structure du Dépôt](#-structure-du-dépôt)
7. [Installation et Déploiement](#-installation-et-déploiement)

---

## 🎯 Contexte et Enjeux

Le MJCC gère plusieurs plateformes numériques destinées à la jeunesse marocaine. L'objectif de ce projet est de **centraliser, croiser et valoriser** ces données éparses afin de fournir aux décideurs des tableaux de bord interactifs et des analyses prédictives. 

Les trois grands objectifs sont :
- **Analyser l'engagement** des jeunes sur les différentes plateformes.
- **Prédire et prévenir l'attrition (Churn)** sur l'application Pass Jeunes.
- **Personnaliser l'expérience** grâce à des recommandations d'offres ciblées basées sur l'IA.

---

## 🏗️ Architecture Technique

Le projet couvre l'intégralité du cycle de vie de la donnée (Data Engineering -> Data Science -> Data Viz) :

1. **Extraction & Transformation (ETL)** : Microsoft SSIS.
2. **Stockage Centralisé (DWH)** : SQL Server (Modélisation en Étoile).
3. **Couche Sémantique (OLAP)** : SQL Server Analysis Services (SSAS) Tabular.
4. **Data Visualisation (BI)** : Power BI.
5. **Intelligence Artificielle (ML)** : Python (Scikit-Learn, XGBoost, Pandas). Les résultats sont écrits dans la table `dbo.ml_score_beneficiaire` du DWH, jointe à `dim_beneficiaire` par le cube SSAS ; un Process Full (TOM) rafraîchit ensuite le cube.

---

## 🗄️ Sources de Données

> ⚠️ **Note Importante sur la Confidentialité** : À l'exception du catalogue des offres *Pass Jeunes* (qui s'appuie sur des données réelles), **l'intégralité des données utilisées dans ce dépôt (profils utilisateurs, transactions, historique associatif, etc.) a été générée de manière synthétique et simulée** via des scripts Python. Aucune donnée réelle de citoyen n'est exposée dans ce projet.

Le Data Warehouse consolide les données issues de **2 systèmes sources hétérogènes**, tous deux relationnels :

- **📱 PassJeunesDB (SQL Server)** : base de l'application Pass Jeunes, offrant des réductions (Transports, Culture, Sport). Contient les profils démographiques, l'historique des transactions (`Operation`, `Solde`), le catalogue d'offres (`Offre`), et le programme de volontariat **Motatawi3** — une table de cette même base, et non un système CSV séparé.
- **🏢 jam3iya_db (MySQL)** : système de gestion de la vie associative et des Maisons de Jeunes (associations, activités, budgets, colonies de vacances).

*(Une clé de réconciliation basée sur la CIN permet de suivre un jeune à travers ces deux systèmes.)*

---

## 📊 Data Warehouse & BI

### Modélisation en Étoile (Star Schema)
Le DWH (`DWH_MJCC`) est construit autour d'une architecture optimisée pour l'analyse :
- **Dimensions (`dim_`)** : `dim_beneficiaire`, `dim_offre`, `dim_association`, `dim_maison_jeunes`, `dim_region`, `dim_temps`.
- **Faits (`fait_`)** : `fait_operations` (transactions Pass Jeunes), `fait_solde` (crédits annuels alloués/consommés), `fait_motatawi3` (missions de volontariat), `fait_activites` (activités Jam3iya).

> Note de conception : une entité `Partenaire` distincte avait été envisagée dans une première maquette, mais n'a pas été retenue dans le schéma final — le nom du partenaire est porté directement par `dim_offre`.

### Power BI Dashboard
Le tableau de bord décisionnel est composé de 6 pages interactives :
1. **Synthèse Exécutive** : KPIs macro-économiques.
2. **Opérations & Offres** : Analyse de la consommation Pass Jeunes.
3. **Volontariat Motatawi3** : Cartographie des missions de bénévolat.
4. **Vie Associative & Maisons** : Analyse budgétaire et infrastructurelle.
5. **Démographie & Inclusion** : Analyse du genre, de l'âge et de l'inclusion spatiale.
6. **Intelligence Artificielle & ML** : Visualisation des prédictions et segments.

---

## 🧠 Modèles de Machine Learning

Les algorithmes Python lisent le DWH via `pyodbc` (module commun `ml_models/ml_common.py`) et écrivent leurs résultats dans `dbo.ml_score_beneficiaire`, par un MERGE transactionnel. Cette table, indexée par l'identifiant source du bénéficiaire, n'est pas vidée par l'ETL : les scores survivent aux rechargements du DWH. Les colonnes et mesures ML sont définies dans `Model.bim` (plus aucune modification du modèle par script).

> Les métriques ci-dessous sont obtenues sur les données **synthétiques** du dépôt (10 000 bénéficiaires, 48 348 opérations, 2021-2024). Le comportement d'abandon y est simulé : elles valident la méthode, pas une performance sur données réelles.

### 1. Prédiction de l'Attrition (Churn)
- **Objectif** : Identifier les jeunes qui risquent de ne plus utiliser le Pass Jeunes.
- **Définition** : churn = aucune opération dans les 6 mois qui suivent la date de coupure, parmi les jeunes inscrits dont le pass reste valide pendant ces 6 mois (l'expiration à 30 ans n'est pas un abandon).
- **Protocole** : validation temporelle. Variables calculées au 2023-12-31 pour l'apprentissage ; sélection du modèle (Logistic Regression, Random Forest, Gradient Boosting, XGBoost, Stacking) et du seuil par validation croisée 5 plis, SMOTE refait dans chaque pli ; test unique sur la coupure 2024-06-30, jamais vue à l'entraînement.
- **Features** : 31 variables (récence, fréquence, montants, fenêtres 30/90/180/365 jours, tendance, parts par catégorie, ancienneté, âge, jours avant expiration du pass).
- **Performance (test hors période)** : modèle retenu Logistic Regression, AUC-ROC 0,81, F1 0,74 (précision 0,62, rappel 0,91) ; référence naïve fondée sur la seule récence : AUC 0,78. Validation croisée : AUC 0,76 à 0,77 selon le modèle.
- **Intégration** : `integrate_churn_powerbi.py` recharge le modèle sauvegardé (`churn_model.joblib`), score les jeunes à la dernière date disponible (risque sur les 6 mois suivants) et publie probabilité, prédiction et segment de risque.

### 2. Segmentation Comportementale (Clustering)
- **Objectif** : Créer des profils types d'utilisateurs.
- **Algorithme** : K-Means sur 15 variables RFM et comportementales ; K choisi par le score de silhouette (K=2, silhouette 0,33).
- **Segments** : *Super-Actif* (21,1 %), *Régulier* (56,3 %), et *Inactif* (22,6 %), segment de règle pour les jeunes sans aucune opération, exclus du K-Means.

### 3. Moteur de Recommandation Personnalisée
- **Objectif** : Suggérer à chaque jeune les offres les plus pertinentes.
- **Algorithme** : Filtrage Collaboratif item-item (Similarité Cosinus) + repli sur les offres les plus populaires.
- **Règles** : 3 offres actives réelles et distinctes par jeune, hors offres déjà utilisées, plus un secteur recommandé.

---

## 📁 Structure du Dépôt

```text
📂 Projet_MJCC/
├── 📁 bi_dashboard/        # Rapports Power BI (.pbix) et thèmes JSON
├── 📁 etl_dwh/             # Scripts SQL de création du DWH et packages SSIS/SSAS
├── 📁 ml_models/           # Scripts Python d'Intelligence Artificielle
│   ├── ML_Churn/           # Prédiction de désabonnement
│   ├── ML_Recommandation/  # Moteur de recommandation d'offres
│   ├── ML_Segmentation/    # Clustering K-Means

├── 📁 reference/           # Référentiel réel des offres partenaires (non confidentiel)
└── 📁 scripts/             # Utilitaires PowerShell et Python (automatisation)
```

> Les données synthétiques de test (CSV, Excel, JSON) ne sont pas versionnées (voir `.gitignore`) pour des raisons de confidentialité institutionnelle. Seul le référentiel des offres partenaires, non confidentiel, est conservé dans `reference/`.

---

## ⚙️ Installation et Déploiement

### Prérequis
- SQL Server 2019+ et SQL Server Management Studio (SSMS)
- SQL Server Analysis Services (SSAS) en mode Tabular
- MySQL (pour jam3iya_db)
- Python 3.9+ — dépendances listées dans `requirements.txt`
- Power BI Desktop

### Étapes de lancement
1. **Base de données** : exécutez les scripts SQL dans `etl_dwh/db/` pour créer les bases sources, `STAGING_MJCC` et `DWH_MJCC`. Pour jam3iya_db, après `fk_validation_cin_trigger.sql`, chargez `source_data_sql/scripts_sql/00_jam3iya_cin_beneficiaires_valides.sql` avant `08_jam3iya_personne_association.sql` (sinon le trigger rejette les personnes liées par CIN). Les données de démonstration se régénèrent avec `python etl_dwh/db/source_data_sql/generate_source_data.py`.
2. **ETL** : lancez le script d'orchestration `python etl_dwh/execute_full_dwh_etl.py` (ou déployez le projet SSIS `etl_dwh/SSIS/ETL_MJCC`) pour charger les données.
3. **Modèle sémantique** : déployez le projet SSAS `etl_dwh/SSIS/SSAS_MJCC` (`Model.bim`) sur votre instance SSAS Tabular, depuis Visual Studio ou avec `python etl_dwh/SSIS/SSAS_MJCC/deploy_model.py`. Le service SQL Browser doit être démarré pour une instance nommée.
4. **Machine Learning** :
   - `pip install -r requirements.txt`
   - Instance par défaut : `localhost`, base `DWH_MJCC`, cube `localhost\SSASTAB` / `SSAS_MJCC_PROD`. Variables d'environnement facultatives : `MJCC_SQL_SERVER`, `MJCC_DWH_DATABASE`, `MJCC_ODBC_DRIVER`, `MJCC_SSAS_SERVER`, `MJCC_SSAS_DATABASE`, `MJCC_TOM_DLL`.
   - `python ml_models/ML_Churn/churn_prediction_v2.py` (entraîne, évalue, sauvegarde le modèle), puis `python ml_models/ML_Churn/integrate_churn_powerbi.py` (score et publie).
   - `python ml_models/ML_Segmentation/segmentation_beneficiaires.py` et `python ml_models/ML_Recommandation/recommandation_offres.py`.
5. **Power BI** : ouvrez `bi_dashboard/MJCC_Dashboard.pbix` et actualisez les données pour visualiser les analyses et les KPIs ML. Le rapport embarque sa propre copie du modèle : après une évolution de `Model.bim` (colonnes ML, types de date), actualisez-le ou reconnectez-le au cube.

---

## 📄 Documentation complémentaire

