"""
=============================================================================
  INTEGRATION ML CHURN -> SQL SERVER -> SSAS -> POWER BI
  Projet MJCC
=============================================================================

  1. Charge le modele evalue et sauvegarde par churn_prediction_v2.py
     (churn_model.joblib : meme pipeline, memes variables, meme seuil).
  2. Calcule les variables a la DERNIERE date disponible dans le DWH et predit le risque
     de churn sur les 6 mois suivants : ce sont de vraies predictions du futur, sur des
     donnees que le modele n'a pas vues a l'entrainement.
  3. Ecrit les scores dans DWH_MJCC.dbo.ml_score_beneficiaire (MERGE, une transaction,
     qui efface aussi les scores des beneficiaires qui ne sont plus scores).
     Cette table n'est pas videe par l'ETL et le cube la joint a dim_beneficiaire.
  4. Demande un Process Full du cube SSAS (les colonnes et mesures churn sont
     definies dans Model.bim).

Usage
    python churn_prediction_v2.py        # entraine, evalue et sauvegarde le modele
    python integrate_churn_powerbi.py    # score et publie
"""

import sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

from churn_prediction_v2 import MODEL_PATH, build_snapshot, extract_data  # noqa: E402
from ml_common import refresh_ssas, upsert_ml_scores  # noqa: E402


def risk_segment(prob: float) -> str:
    """Segment de risque selon la probabilite de churn."""
    if prob < 0.3:
        return "Faible"
    if prob < 0.6:
        return "Moyen"
    return "Eleve"


def score(df_benef: pd.DataFrame, df_ops: pd.DataFrame, bundle: dict, score_date: pd.Timestamp) -> pd.DataFrame:
    X, _, ids = build_snapshot(df_benef, df_ops, score_date, bundle["categories"], with_label=False)
    X = X[bundle["features"]]
    proba = bundle["model"].predict_proba(X)[:, 1]
    source_ids = df_benef.set_index("beneficiaire_id").loc[ids, "source_id"].to_numpy()
    return pd.DataFrame({
        "beneficiaire_source_id": source_ids.astype(int),
        "churn_probability": np.round(proba, 4),
        "churn_predicted": proba >= bundle["threshold"],
        "churn_risk_segment": [risk_segment(p) for p in proba],
        "churn_date_score": score_date.date(),
        "churn_modele": f"{bundle['model_name']} (entraine au {bundle['trained_cutoff']})",
    })


def main():
    if not MODEL_PATH.is_file():
        raise SystemExit(f"{MODEL_PATH.name} introuvable : lancez d'abord churn_prediction_v2.py")
    bundle = joblib.load(MODEL_PATH)
    print(f"Modele : {bundle['model_name']} | seuil {bundle['threshold']:.3f} | "
          f"AUC test {bundle['metrics']['test']['auc']:.3f}")

    df_benef, df_ops = extract_data()
    score_date = df_ops["date_complete"].max().normalize()
    print("\n" + "=" * 70)
    print(f"Scoring a la date {score_date.date()} (risque sur les 6 mois suivants)")
    print("=" * 70)
    scores = score(df_benef, df_ops, bundle, score_date)
    print(f"  Beneficiaires scores (pass valide sur tout l'horizon) : {len(scores):,}")
    for seg in ("Faible", "Moyen", "Eleve"):
        print(f"  Risque {seg:<7}: {(scores['churn_risk_segment'] == seg).sum():,}")

    # clear_missing : dans la meme transaction, les beneficiaires qui ne sont plus scores
    # (pass expire ou expirant dans l'horizon) perdent leur ancien score.
    n = upsert_ml_scores(scores, ["churn_probability", "churn_predicted", "churn_risk_segment",
                                  "churn_date_score", "churn_modele"], clear_missing=True)
    print(f"  {n:,} lignes ecrites dans dbo.ml_score_beneficiaire")

    refresh_ssas()
    print("\nINTEGRATION TERMINEE : colonnes churn_* et mesures Taux_Churn_Predit, "
          "Nb_Beneficiaires_A_Risque, Score_Churn_Moyen disponibles dans le cube.")


if __name__ == "__main__":
    main()
