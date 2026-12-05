"""
=============================================================================
  MOTEUR DE RECOMMANDATION D'OFFRES PERSONNALISEES
  Projet MJCC - Pass Jeunes
=============================================================================

Ce module implémente un moteur de recommandation hybride :
    1. Collaborative Filtering (Similarité Cosinus sur matrice bénéficiaire x offre).
    2. Content-Based Filtering (Affinité par secteur en fallback).
    3. Recommandation des 3 meilleures offres par jeune.
    4. Intégration dans SQL Server (dbo.ml_score_beneficiaire) puis rafraîchissement SSAS.

Fonctions principales :
    - extract_data : Importation des données du Data Warehouse.
    - build_interaction_matrix : Création de la matrice user-item et similarités.
    - generate_recommendations : Génération des recommandations personnalisées.
    - visualize_recommendations : Création du tableau de bord d'analyse.
    - update_sql_and_ssas : Sauvegarde dans la base de données et modèle SSAS.
"""

import os
import sys
import warnings
from datetime import date
from pathlib import Path

import matplotlib
import matplotlib.pyplot as plt
import pandas as pd
from matplotlib.gridspec import GridSpec
from sklearn.metrics.pairwise import cosine_similarity

warnings.filterwarnings('ignore', category=FutureWarning)
matplotlib.use('Agg')

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ml_common import read_sql, refresh_ssas, upsert_ml_scores  # noqa: E402


def extract_data() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Extrait les données nécessaires depuis DWH_MJCC."""
    print("=" * 70)
    print("ETAPE 1 : Extraction des données")
    print("=" * 70)

    df_benef = read_sql("""
        SELECT beneficiaire_id, source_id, genre, tranche_age, statut_pass,
               en_situation_handicap, est_membre_association
        FROM dbo.dim_beneficiaire
    """)

    df_ops = read_sql("""
        SELECT f.beneficiaire_id, f.offre_id, f.nb_operations, f.montant_reduction,
               r.region, o.nom_offre, o.nom_partenaire, o.secteur, o.categorie
        FROM dbo.fait_operations f
        INNER JOIN dbo.dim_region r ON f.region_id = r.region_id
        INNER JOIN dbo.dim_offre o ON f.offre_id = o.offre_id
    """)

    df_offres = read_sql("""
        SELECT offre_id, nom_offre, nom_partenaire, secteur, categorie, region_offre, actif
        FROM dbo.dim_offre
        WHERE actif = 1
    """)
    
    print(f"  Bénéficiaires : {len(df_benef):,}")
    print(f"  Opérations    : {len(df_ops):,}")
    print(f"  Offres actives : {len(df_offres):,}")
    return df_benef, df_ops, df_offres


def build_interaction_matrix(df_ops: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Construit la matrice user-item et calcule les similarités d'items."""
    print("\n" + "=" * 70)
    print("ETAPE 2 : Construction de la Matrice d'Interaction & Scoring")
    print("=" * 70)

    user_item_matrix = df_ops.pivot_table(
        index='beneficiaire_id',
        columns='offre_id',
        values='nb_operations',
        aggfunc='sum',
        fill_value=0
    )

    print(f"  Matrice User-Item : {user_item_matrix.shape[0]:,} utilisateurs x {user_item_matrix.shape[1]:,} offres")

    item_similarity = cosine_similarity(user_item_matrix.T)
    item_similarity_df = pd.DataFrame(
        item_similarity,
        index=user_item_matrix.columns,
        columns=user_item_matrix.columns
    )

    top_global_offres = df_ops.groupby('offre_id').agg(
        total_ops=('nb_operations', 'sum'),
        nom_offre=('nom_offre', 'first'),
        secteur=('secteur', 'first')
    ).sort_values('total_ops', ascending=False)

    return user_item_matrix, item_similarity_df, top_global_offres


def generate_recommendations(df_benef: pd.DataFrame, df_ops: pd.DataFrame, df_offres: pd.DataFrame, 
                             user_item_matrix: pd.DataFrame, item_similarity_df: pd.DataFrame, 
                             top_global_offres: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Génère le top 3 des offres recommandées pour chaque bénéficiaire."""
    print("\n" + "=" * 70)
    print("ETAPE 3 : Génération des Top 3 Recommandations")
    print("=" * 70)

    offre_name_map = {r['offre_id']: f"{r['nom_offre']} ({r['nom_partenaire']})" for _, r in df_offres.iterrows()}

    user_fav_secteur = df_ops.groupby(['beneficiaire_id', 'secteur'])['nb_operations'].sum().reset_index()
    user_fav_secteur = user_fav_secteur.sort_values(['beneficiaire_id', 'nb_operations'], ascending=[True, False])
    user_top_secteur = user_fav_secteur.groupby('beneficiaire_id').first()['secteur'].to_dict()

    global_top_secteurs = df_ops['secteur'].value_counts().index.tolist()
    offres_actives = set(df_offres['offre_id'])
    top_global_actives = [oid for oid in top_global_offres.index if oid in offres_actives]
    recommandations = []

    for bid in df_benef['beneficiaire_id']:
        fav_sec = user_top_secteur.get(bid, global_top_secteurs[0])
        
        if bid in user_item_matrix.index:
            user_history = user_item_matrix.loc[bid]
            used_offres = set(user_history[user_history > 0].index)
            
            scores = pd.Series(0.0, index=user_item_matrix.columns)
            for used_id, weight in user_history[user_history > 0].items():
                if used_id in item_similarity_df.index:
                    scores += item_similarity_df[used_id] * weight
            
            scores = scores.drop(labels=list(used_offres), errors='ignore')
            scores = scores[scores.index.isin(offres_actives)]   # jamais d'offre inactive
            candidats = scores[scores > 0].sort_values(ascending=False).index.tolist()
            candidats += [oid for oid in top_global_actives if oid not in used_offres]
        else:
            used_offres = set()
            candidats = list(top_global_actives)

        # Top 3 de vraies offres actives, sans doublon de libelle : une meme offre existe
        # parfois en plusieurs exemplaires (une par ville) sous le meme nom et partenaire.
        deja_vus = {offre_name_map.get(oid) for oid in used_offres}
        recs = []
        for oid in candidats:
            nom = offre_name_map.get(oid)
            if nom is None or nom in deja_vus:
                continue
            deja_vus.add(nom)
            recs.append(nom)
            if len(recs) == 3:
                break
        recs += [None] * (3 - len(recs))
        rec_1, rec_2, rec_3 = recs

        recommandations.append({
            'beneficiaire_id': bid,
            'recommandation_offre_1': rec_1,
            'recommandation_offre_2': rec_2,
            'recommandation_offre_3': rec_3,
            'secteur_recommande': fav_sec
        })

    df_recs = pd.DataFrame(recommandations)
    print(f"  Recommandations générées pour {len(df_recs):,} bénéficiaires")
    
    return df_recs, offre_name_map


def visualize_recommendations(df_recs: pd.DataFrame, df_offres: pd.DataFrame, user_item_matrix: pd.DataFrame, 
                              item_similarity_df: pd.DataFrame, offre_name_map: dict, output_dir: str):
    """Crée un tableau de bord visuel des recommandations générées."""
    print("\n" + "=" * 70)
    print("ETAPE 4 : Visualisations")
    print("=" * 70)

    os.makedirs(output_dir, exist_ok=True)

    COLORS = {'bg_dark': '#0A1628', 'bg_card': '#1A2A44', 'text': '#E0E0E0', 'grid': '#2A3A54'}
    plt.rcParams.update({'figure.facecolor': COLORS['bg_dark'], 'axes.facecolor': COLORS['bg_card'],
                         'axes.edgecolor': COLORS['grid'], 'axes.labelcolor': COLORS['text'],
                         'text.color': COLORS['text'], 'xtick.color': COLORS['text'],
                         'ytick.color': COLORS['text'], 'font.size': 11})

    fig = plt.figure(figsize=(18, 10))
    gs = GridSpec(2, 2, figure=fig, hspace=0.35, wspace=0.3)
    fig.suptitle('MOTEUR DE RECOMMANDATION D\'OFFRES PERSONNALISEES', fontsize=18, fontweight='bold', color='white', y=0.98)

    ax1 = fig.add_subplot(gs[0, 0])
    sec_counts = df_recs['secteur_recommande'].value_counts()
    ax1.barh(sec_counts.index, sec_counts.values, color=['#4FC3F7', '#66BB6A', '#FFA726', '#EF5350', '#AB47BC', '#26C6DA'][:len(sec_counts)])
    ax1.set_title('Secteurs Recommandés', fontweight='bold')

    ax2 = fig.add_subplot(gs[0, 1])
    top_rec1 = df_recs['recommandation_offre_1'].value_counts().head(10).sort_values(ascending=True)
    labels = [t[:35] + '...' if len(t) > 35 else t for t in top_rec1.index]
    ax2.barh(labels, top_rec1.values, color='#66BB6A')
    ax2.set_title('Top 10 Offres #1 Recommandées', fontweight='bold')

    ax3 = fig.add_subplot(gs[1, 0])
    sample_sim = item_similarity_df.iloc[:12, :12]
    sample_labels = [offre_name_map.get(col, f'Offre_{col}')[:20] for col in sample_sim.columns]
    ax3.imshow(sample_sim.values, cmap='YlGnBu')
    ax3.set_xticks(range(12)); ax3.set_yticks(range(12))
    ax3.set_xticklabels(sample_labels, rotation=45, ha='right', fontsize=7)
    ax3.set_yticklabels(sample_labels, fontsize=7)
    ax3.set_title('Similarité Cosinus (Sample)', fontweight='bold')

    ax4 = fig.add_subplot(gs[1, 1])
    ax4.axis('off')
    stats = f"Bénéficiaires: {len(df_recs):,}\nOffres: {len(df_offres):,}\nMatrice: {user_item_matrix.shape[0]}x{user_item_matrix.shape[1]}"
    ax4.text(0.1, 0.5, stats, fontsize=12, bbox=dict(facecolor='#1A2A44', edgecolor='#4FC3F7', alpha=0.9))

    plt.savefig(os.path.join(output_dir, '01_recommandation_dashboard.png'), dpi=150, bbox_inches='tight', facecolor=COLORS['bg_dark'], edgecolor='none')
    plt.close()


def update_sql_and_ssas(df_recs: pd.DataFrame, df_benef: pd.DataFrame):
    """Écrit les recommandations dans dbo.ml_score_beneficiaire puis rafraîchit le cube SSAS."""
    print("\n" + "=" * 70)
    print("ETAPE 5 : Intégration SQL Server (DWH_MJCC) + SSAS")
    print("=" * 70)

    out = df_recs.merge(df_benef[['beneficiaire_id', 'source_id']], on='beneficiaire_id', how='inner')
    out = out.rename(columns={'source_id': 'beneficiaire_source_id'})
    out['beneficiaire_source_id'] = out['beneficiaire_source_id'].astype(int)
    out['recommandation_date'] = date.today()
    cols = ['recommandation_offre_1', 'recommandation_offre_2', 'recommandation_offre_3',
            'secteur_recommande', 'recommandation_date']
    n = upsert_ml_scores(out, cols)
    print(f"  {n:,} recommandations écrites dans dbo.ml_score_beneficiaire")
    refresh_ssas()


def main():
    """Point d'entrée du moteur de recommandation."""
    OUTPUT_DIR = str(Path(__file__).parent)

    df_benef, df_ops, df_offres = extract_data()
    user_item_matrix, item_similarity_df, top_global_offres = build_interaction_matrix(df_ops)
    df_recs, offre_name_map = generate_recommendations(df_benef, df_ops, df_offres, user_item_matrix, item_similarity_df, top_global_offres)
    
    visualize_recommendations(df_recs, df_offres, user_item_matrix, item_similarity_df, offre_name_map, OUTPUT_DIR)
    update_sql_and_ssas(df_recs, df_benef)


if __name__ == "__main__":
    main()
