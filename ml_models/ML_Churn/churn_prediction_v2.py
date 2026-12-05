"""
=============================================================================
  PREDICTION DU CHURN - Pass Jeunes (Projet MJCC)
=============================================================================

Definition
    A une date de coupure T, un beneficiaire dont le pass est valide est "churne"
    s'il ne fait AUCUNE operation dans les 6 mois qui suivent (]T, T + 6 mois]).

Variables (toutes calculees avec les seules donnees connues a T)
    RFM, activite sur 30/90/180/365 jours, tendance recente, diversite des offres,
    repartition par categorie, anciennete, age et jours restants avant l'expiration
    du pass (30 ans), genre, handicap, adhesion associative.
    Les attributs instantanes calcules apres T (statut_pass, tranche_age du DWH)
    ne sont PAS utilises : ils feraient fuir l'information du futur.

Protocole d'evaluation (validation temporelle)
    1. Jeu d'apprentissage : coupure 2023-12-31, etiquettes sur 2024-01..06.
    2. Selection du modele par validation croisee 5 plis sur ce seul jeu ;
       SMOTE et normalisation sont dans le pipeline, donc refaits dans chaque pli.
       Le seuil de decision est choisi sur les predictions hors-pli (meilleur F1).
    3. Test unique, hors periode : coupure 2024-06-30, etiquettes sur 2024-07..12.
    4. Le modele retenu est re-entraine sur le jeu le plus recent (coupure 2024-06-30)
       et sauvegarde (churn_model.joblib) pour integrate_churn_powerbi.py, qui score
       les beneficiaires a la derniere date disponible.

Usage
    python churn_prediction_v2.py
"""

import warnings
from datetime import datetime
from pathlib import Path

import joblib
import matplotlib
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from imblearn.over_sampling import SMOTE
from imblearn.pipeline import Pipeline
from matplotlib.gridspec import GridSpec
from sklearn.ensemble import GradientBoostingClassifier, RandomForestClassifier, StackingClassifier
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    average_precision_score,
    classification_report,
    confusion_matrix,
    f1_score,
    precision_recall_curve,
    precision_score,
    recall_score,
    roc_auc_score,
    roc_curve,
)
from sklearn.model_selection import StratifiedKFold, cross_val_predict, cross_validate
from sklearn.preprocessing import StandardScaler

warnings.filterwarnings("ignore", category=UserWarning)
matplotlib.use("Agg")

HERE = Path(__file__).resolve().parent
MODEL_PATH = HERE / "churn_model.joblib"

CUTOFF_TRAIN = pd.Timestamp("2023-12-31")
CUTOFF_TEST = pd.Timestamp("2024-06-30")
HORIZON = pd.DateOffset(months=6)
AGE_EXPIRATION_PASS = 30
RANDOM_STATE = 42


# ---------------------------------------------------------------------------
#  Donnees
# ---------------------------------------------------------------------------

def extract_data() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Charge les beneficiaires et les operations depuis DWH_MJCC."""
    import sys
    sys.path.insert(0, str(HERE.parent))
    from ml_common import read_sql

    print("=" * 70)
    print("ETAPE 1 : Extraction des donnees depuis DWH_MJCC")
    print("=" * 70)
    df_benef = read_sql("""
        SELECT beneficiaire_id, source_id, genre, date_naissance, date_inscription,
               en_situation_handicap, est_membre_association
        FROM dbo.dim_beneficiaire
    """)
    df_ops = read_sql("""
        SELECT f.beneficiaire_id, t.date_complete, f.montant_reduction, f.nb_operations,
               f.offre_id, o.categorie, t.est_weekend
        FROM dbo.fait_operations f
        INNER JOIN dbo.dim_temps t ON f.temps_id = t.temps_id
        INNER JOIN dbo.dim_offre o ON f.offre_id = o.offre_id
    """)
    print(f"  Beneficiaires : {len(df_benef):,} | Operations : {len(df_ops):,}")
    return prepare_frames(df_benef, df_ops)


def prepare_frames(df_benef: pd.DataFrame, df_ops: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    df_benef = df_benef.copy()
    df_ops = df_ops.copy()
    for col in ("date_naissance", "date_inscription"):
        df_benef[col] = pd.to_datetime(df_benef[col])
    df_benef["date_expiration"] = df_benef["date_naissance"] + pd.DateOffset(years=AGE_EXPIRATION_PASS)
    df_ops["date_complete"] = pd.to_datetime(df_ops["date_complete"])
    df_ops["montant_reduction"] = df_ops["montant_reduction"].astype(float)
    df_ops["nb_operations"] = df_ops["nb_operations"].astype(int)
    df_ops["est_weekend"] = df_ops["est_weekend"].astype(int)
    return df_benef, df_ops


# ---------------------------------------------------------------------------
#  Variables a une date de coupure
# ---------------------------------------------------------------------------

def build_snapshot(df_benef: pd.DataFrame, df_ops: pd.DataFrame, cutoff: pd.Timestamp,
                   categories: list[str], with_label: bool = True):
    """
    Construit les variables a la date `cutoff` pour les beneficiaires inscrits a cette date
    et dont le pass reste valide pendant tout l'horizon (cutoff + 6 mois). Un pass qui expire
    pendant l'horizon (30e anniversaire) n'est pas un abandon : ces jeunes sont exclus, sinon
    ils seraient etiquetes churn d'office. Renvoie (X, y, ids) ; y vaut None si with_label=False.
    """
    pop = df_benef[(df_benef["date_inscription"] <= cutoff)
                   & (df_benef["date_expiration"] > cutoff + HORIZON)].copy()
    pop = pop.set_index("beneficiaire_id")
    obs = df_ops[(df_ops["date_complete"] <= cutoff) & df_ops["beneficiaire_id"].isin(pop.index)]

    X = pd.DataFrame(index=pop.index)
    g = obs.groupby("beneficiaire_id")
    X["nb_ops_total"] = g["nb_operations"].sum()
    X["montant_total"] = g["montant_reduction"].sum()
    X["montant_moyen"] = g["montant_reduction"].mean()
    X["nb_offres_distinctes"] = g["offre_id"].nunique()
    X["nb_categories_distinctes"] = g["categorie"].nunique()
    X["ratio_weekend"] = g["est_weekend"].mean()
    derniere = g["date_complete"].max()

    def gaps(dates: pd.Series) -> float:
        d = np.sort(dates.values)
        return float(np.diff(d).mean() / np.timedelta64(1, "D")) if len(d) > 1 else np.nan
    X["intervalle_moyen_jours"] = g["date_complete"].apply(gaps)

    for jours in (30, 90, 180, 365):
        recent = obs[obs["date_complete"] > cutoff - pd.Timedelta(days=jours)].groupby("beneficiaire_id")
        X[f"nb_ops_{jours}j"] = recent["nb_operations"].sum()
        if jours in (90, 365):
            X[f"montant_{jours}j"] = recent["montant_reduction"].sum()
    precedent = obs[(obs["date_complete"] <= cutoff - pd.Timedelta(days=90))
                    & (obs["date_complete"] > cutoff - pd.Timedelta(days=180))].groupby("beneficiaire_id")
    X["nb_ops_90_180j"] = precedent["nb_operations"].sum()

    parts = obs.pivot_table(index="beneficiaire_id", columns="categorie", values="nb_operations",
                            aggfunc="sum", fill_value=0)
    for cat in categories:
        col = parts[cat] if cat in parts.columns else 0
        X[f"part_{cat.lower()}"] = (col / X["nb_ops_total"]).reindex(X.index) if cat in parts.columns else 0.0

    X = X.fillna({c: 0 for c in X.columns if c != "intervalle_moyen_jours"})
    X["a_deja_utilise"] = (X["nb_ops_total"] > 0).astype(int)
    X["anciennete_jours"] = (cutoff - pop["date_inscription"]).dt.days
    # sans operation : recence = anciennete (au lieu d'une valeur sentinelle 999)
    X["recence_jours"] = (cutoff - derniere.reindex(X.index)).dt.days.fillna(X["anciennete_jours"])
    X["intervalle_moyen_jours"] = X["intervalle_moyen_jours"].fillna(X["anciennete_jours"])
    X["frequence_mensuelle"] = X["nb_ops_total"] / np.maximum(X["anciennete_jours"] / 30.0, 1)
    X["tendance_90j"] = X["nb_ops_90j"] - X["nb_ops_90_180j"]
    X["age_annees"] = (cutoff - pop["date_naissance"]).dt.days / 365.25
    X["jours_avant_expiration"] = (pop["date_expiration"] - cutoff).dt.days
    X["genre_homme"] = (pop["genre"] == "Homme").astype(int)
    X["en_situation_handicap"] = pop["en_situation_handicap"].fillna(0).astype(int)
    X["est_membre_association"] = pop["est_membre_association"].fillna(0).astype(int)
    X = X.replace([np.inf, -np.inf], 0).astype(float)

    y = None
    if with_label:
        futur = df_ops[(df_ops["date_complete"] > cutoff) & (df_ops["date_complete"] <= cutoff + HORIZON)]
        actifs = set(futur["beneficiaire_id"].unique())
        y = pd.Series([0 if i in actifs else 1 for i in X.index], index=X.index, name="churned")
    return X, y, X.index.to_numpy()


# ---------------------------------------------------------------------------
#  Modeles
# ---------------------------------------------------------------------------

def candidate_models() -> dict:
    """Pipelines candidats : SMOTE et normalisation sont refaits dans chaque pli."""
    from xgboost import XGBClassifier

    def pipe(model, scale=False):
        steps = [("smote", SMOTE(random_state=RANDOM_STATE))]
        if scale:
            steps.append(("scaler", StandardScaler()))
        steps.append(("model", model))
        return Pipeline(steps)

    rf = RandomForestClassifier(n_estimators=300, max_depth=10, min_samples_leaf=5,
                                random_state=RANDOM_STATE, n_jobs=-1)
    gb = GradientBoostingClassifier(n_estimators=200, max_depth=3, learning_rate=0.05,
                                    subsample=0.8, random_state=RANDOM_STATE)
    xgb = XGBClassifier(n_estimators=300, max_depth=4, learning_rate=0.05, subsample=0.8,
                        colsample_bytree=0.8, eval_metric="logloss", random_state=RANDOM_STATE, n_jobs=-1)
    stack = StackingClassifier(
        estimators=[("rf", rf), ("gb", gb), ("xgb", xgb)],
        final_estimator=LogisticRegression(max_iter=1000, random_state=RANDOM_STATE),
        cv=5, n_jobs=-1,
    )
    return {
        "Logistic Regression": pipe(LogisticRegression(C=0.5, max_iter=2000, random_state=RANDOM_STATE), scale=True),
        "Random Forest": pipe(rf),
        "Gradient Boosting": pipe(gb),
        "XGBoost": pipe(xgb),
        "Stacking (RF+GB+XGB, meta LR)": pipe(stack),
    }


def select_model(X: pd.DataFrame, y: pd.Series) -> tuple[str, dict]:
    print("\n" + "=" * 70)
    print("ETAPE 3 : Selection par validation croisee 5 plis (jeu d'apprentissage seul)")
    print("=" * 70)
    cv = StratifiedKFold(n_splits=5, shuffle=True, random_state=RANDOM_STATE)
    cv_results = {}
    for name, model in candidate_models().items():
        res = cross_validate(model, X, y, cv=cv, scoring=["roc_auc", "f1", "average_precision"], n_jobs=1)
        cv_results[name] = {k: (res[f"test_{k}"].mean(), res[f"test_{k}"].std())
                            for k in ("roc_auc", "f1", "average_precision")}
        r = cv_results[name]
        print(f"  {name:<32} AUC {r['roc_auc'][0]:.3f} (+/-{r['roc_auc'][1]:.3f})"
              f" | F1 {r['f1'][0]:.3f} | PR-AUC {r['average_precision'][0]:.3f}")
    best = max(cv_results, key=lambda n: cv_results[n]["roc_auc"][0])
    print(f"\n  >>> Modele retenu (meilleure AUC en CV) : {best}")
    return best, cv_results


def choose_threshold(model, X: pd.DataFrame, y: pd.Series) -> float:
    """Seuil qui maximise le F1 sur les predictions hors-pli du jeu d'apprentissage."""
    cv = StratifiedKFold(n_splits=5, shuffle=True, random_state=RANDOM_STATE)
    proba = cross_val_predict(model, X, y, cv=cv, method="predict_proba")[:, 1]
    prec, rec, thr = precision_recall_curve(y, proba)
    f1 = 2 * prec * rec / np.maximum(prec + rec, 1e-9)
    return float(thr[np.argmax(f1[:-1])])


def evaluate(y_true, proba, threshold) -> dict:
    pred = (proba >= threshold).astype(int)
    return {
        "accuracy": accuracy_score(y_true, pred), "precision": precision_score(y_true, pred),
        "recall": recall_score(y_true, pred), "f1": f1_score(y_true, pred),
        "auc": roc_auc_score(y_true, proba), "pr_auc": average_precision_score(y_true, proba),
        "pred": pred,
    }


# ---------------------------------------------------------------------------
#  Rapport
# ---------------------------------------------------------------------------

def save_report(best, cv_results, test, baseline_auc, threshold, y_test, proba_test, importances,
                n_train, n_test, churn_train, churn_test, n_features):
    print("\n" + "=" * 70)
    print("ETAPE 6 : Graphiques et resume")
    print("=" * 70)
    colors = {"bg": "#0A1628", "card": "#1A2A44", "text": "#E0E0E0", "grid": "#2A3A54",
              "blue": "#4FC3F7", "green": "#66BB6A", "red": "#EF5350", "purple": "#AB47BC"}
    plt.rcParams.update({"figure.facecolor": colors["bg"], "axes.facecolor": colors["card"],
                         "axes.edgecolor": colors["grid"], "axes.labelcolor": colors["text"],
                         "text.color": colors["text"], "xtick.color": colors["text"],
                         "ytick.color": colors["text"], "font.size": 10})

    fig = plt.figure(figsize=(20, 10))
    gs = GridSpec(2, 3, figure=fig, hspace=0.4, wspace=0.3)
    fig.suptitle("PREDICTION DU CHURN - validation croisee (2023-12-31) et test hors periode (2024-06-30)",
                 fontsize=15, fontweight="bold", color="white")

    ax = fig.add_subplot(gs[0, 0:2])
    names = list(cv_results)
    x = np.arange(len(names))
    for i, (metric, color) in enumerate([("roc_auc", colors["blue"]), ("f1", colors["green"]),
                                         ("average_precision", colors["purple"])]):
        vals = [cv_results[n][metric][0] for n in names]
        errs = [cv_results[n][metric][1] for n in names]
        ax.bar(x + i * 0.27, vals, 0.27, yerr=errs, color=color, alpha=0.85, label=metric.upper())
    ax.set_xticks(x + 0.27)
    ax.set_xticklabels(names, fontsize=8, rotation=10)
    ax.set_ylim(0, 1.05)
    ax.set_title("Validation croisee 5 plis (moyenne +/- ecart-type)", fontweight="bold")
    ax.legend(fontsize=8)
    ax.grid(axis="y", alpha=0.2)

    ax = fig.add_subplot(gs[0, 2])
    fpr, tpr, _ = roc_curve(y_test, proba_test)
    ax.plot(fpr, tpr, color=colors["blue"], lw=2, label=f"{best} ({test['auc']:.3f})")
    ax.plot([0, 1], [0, 1], "w--", alpha=0.3, label=f"Hasard (0.500) | regle recence : {baseline_auc:.3f}")
    ax.set_title("ROC - test hors periode", fontweight="bold")
    ax.set_xlabel("FPR"); ax.set_ylabel("TPR")
    ax.legend(fontsize=7, loc="lower right")
    ax.grid(alpha=0.2)

    ax = fig.add_subplot(gs[1, 0])
    cm = confusion_matrix(y_test, test["pred"])
    ax.imshow(cm, cmap="Blues", alpha=0.8)
    ax.set_xticks([0, 1]); ax.set_yticks([0, 1])
    ax.set_xticklabels(["Actif", "Churne"]); ax.set_yticklabels(["Actif", "Churne"])
    ax.set_title(f"Matrice de confusion (seuil {threshold:.2f})", fontweight="bold")
    for i in range(2):
        for j in range(2):
            ax.text(j, i, f"{cm[i, j]:,}", ha="center", va="center", fontsize=16, fontweight="bold")

    ax = fig.add_subplot(gs[1, 1])
    ax.hist(proba_test[y_test == 0], bins=40, alpha=0.7, color=colors["green"], label="Actifs")
    ax.hist(proba_test[y_test == 1], bins=40, alpha=0.7, color=colors["red"], label="Churnes")
    ax.axvline(threshold, color="white", ls="--", label=f"Seuil {threshold:.2f}")
    ax.set_title("Probabilites predites (test)", fontweight="bold")
    ax.legend(fontsize=8)

    ax = fig.add_subplot(gs[1, 2])
    top = importances.sort_values().tail(12)
    ax.barh(top.index, top.values, color=plt.cm.viridis(np.linspace(0.3, 0.95, len(top))))
    ax.set_title("Importance par permutation (test, AUC)", fontweight="bold")
    ax.tick_params(axis="y", labelsize=8)
    fig.savefig(HERE / "01_model_comparison_v2.png", dpi=150, bbox_inches="tight", facecolor=colors["bg"])
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(12, 9))
    top = importances.sort_values().tail(20)
    ax.barh(top.index, top.values, color=plt.cm.viridis(np.linspace(0.3, 0.95, len(top))))
    for i, v in enumerate(top.values):
        ax.text(v, i, f" {v:.4f}", va="center", fontsize=9)
    ax.set_title(f"Top 20 variables - importance par permutation sur le test ({best})", fontweight="bold")
    fig.tight_layout()
    fig.savefig(HERE / "02_feature_importance_v2.png", dpi=150, bbox_inches="tight", facecolor=colors["bg"])
    plt.close(fig)

    report = classification_report(y_test, test["pred"], target_names=["Actif", "Churne"])
    with open(HERE / "churn_model_summary_v2.txt", "w", encoding="utf-8") as f:
        f.write("=" * 70 + "\nPREDICTION DU CHURN - Pass Jeunes (Projet MJCC)\n" + "=" * 70 + "\n\n")
        f.write("Definition : aucune operation dans les 6 mois qui suivent la date de coupure.\n")
        f.write(f"Apprentissage : coupure {CUTOFF_TRAIN.date()} - {n_train:,} beneficiaires, churn {churn_train:.1%}\n")
        f.write(f"Test hors periode : coupure {CUTOFF_TEST.date()} - {n_test:,} beneficiaires, churn {churn_test:.1%}\n")
        f.write(f"Variables : {n_features}\n\n")
        f.write("VALIDATION CROISEE 5 PLIS (jeu d'apprentissage, SMOTE dans chaque pli) :\n")
        for name, r in cv_results.items():
            f.write(f"  {name:<32} AUC {r['roc_auc'][0]:.4f} (+/- {r['roc_auc'][1]:.4f})"
                    f"  F1 {r['f1'][0]:.4f} (+/- {r['f1'][1]:.4f})"
                    f"  PR-AUC {r['average_precision'][0]:.4f}\n")
        f.write(f"\nMODELE RETENU : {best} (meilleure AUC en validation croisee)\n")
        f.write(f"Seuil de decision : {threshold:.4f} (meilleur F1 hors-pli sur l'apprentissage)\n\n")
        f.write("TEST HORS PERIODE (evalue une seule fois) :\n")
        f.write(f"  AUC {test['auc']:.4f} | PR-AUC {test['pr_auc']:.4f} | F1 {test['f1']:.4f} | "
                f"Precision {test['precision']:.4f} | Rappel {test['recall']:.4f} | Accuracy {test['accuracy']:.4f}\n")
        f.write(f"  Reference naive (score = recence) : AUC {baseline_auc:.4f}\n\n")
        f.write("RAPPORT DE CLASSIFICATION (test) :\n" + report)
    print(f"  Fichiers ecrits dans {HERE}")


# ---------------------------------------------------------------------------

def main(df_benef: pd.DataFrame = None, df_ops: pd.DataFrame = None):
    if df_benef is None:
        df_benef, df_ops = extract_data()
    else:
        df_benef, df_ops = prepare_frames(df_benef, df_ops)

    print("\n" + "=" * 70)
    print("ETAPE 2 : Variables aux dates de coupure")
    print("=" * 70)
    categories = sorted(df_ops["categorie"].dropna().unique().tolist())
    X_train, y_train, _ = build_snapshot(df_benef, df_ops, CUTOFF_TRAIN, categories)
    X_test, y_test, _ = build_snapshot(df_benef, df_ops, CUTOFF_TEST, categories)
    print(f"  Apprentissage ({CUTOFF_TRAIN.date()}) : {len(X_train):,} beneficiaires, churn {y_train.mean():.1%}")
    print(f"  Test          ({CUTOFF_TEST.date()}) : {len(X_test):,} beneficiaires, churn {y_test.mean():.1%}")
    print(f"  Variables : {X_train.shape[1]}")

    best, cv_results = select_model(X_train, y_train)

    print("\n" + "=" * 70)
    print("ETAPE 4 : Seuil de decision et test hors periode")
    print("=" * 70)
    model = candidate_models()[best]
    threshold = choose_threshold(model, X_train, y_train)
    model.fit(X_train, y_train)
    proba_test = model.predict_proba(X_test)[:, 1]
    test = evaluate(y_test, proba_test, threshold)
    baseline_auc = roc_auc_score(y_test, X_test["recence_jours"])
    print(f"  Seuil : {threshold:.3f}")
    print(f"  Test : AUC {test['auc']:.4f} | PR-AUC {test['pr_auc']:.4f} | F1 {test['f1']:.4f} | "
          f"Precision {test['precision']:.4f} | Rappel {test['recall']:.4f}")
    print(f"  Reference naive (recence seule) : AUC {baseline_auc:.4f}")

    perm = permutation_importance(model, X_test, y_test, scoring="roc_auc", n_repeats=5,
                                  random_state=RANDOM_STATE, n_jobs=1)
    importances = pd.Series(perm.importances_mean, index=X_test.columns)

    print("\n" + "=" * 70)
    print("ETAPE 5 : Re-entrainement sur la coupure la plus recente et sauvegarde")
    print("=" * 70)
    final_model = candidate_models()[best]
    final_model.fit(X_test, y_test)
    joblib.dump({
        "model": final_model, "model_name": best, "features": list(X_train.columns),
        "categories": categories, "threshold": threshold, "horizon_months": 6,
        "trained_cutoff": str(CUTOFF_TEST.date()), "trained_at": datetime.now().isoformat(timespec="seconds"),
        "metrics": {"cv": {k: {m: v[0] for m, v in r.items()} for k, r in cv_results.items()},
                    "test": {k: v for k, v in test.items() if k != "pred"}, "baseline_recence_auc": baseline_auc},
    }, MODEL_PATH)
    print(f"  Modele sauvegarde : {MODEL_PATH.name}")

    save_report(best, cv_results, test, baseline_auc, threshold, y_test.to_numpy(), proba_test, importances,
                len(X_train), len(X_test), y_train.mean(), y_test.mean(), X_train.shape[1])
    return test


if __name__ == "__main__":
    main()
