"""
Deploie Model.bim sur l'instance SSAS Tabular, sans Visual Studio, puis lance un Process Full.

    python etl_dwh/SSIS/SSAS_MJCC/deploy_model.py            # deploie et traite
    python etl_dwh/SSIS/SSAS_MJCC/deploy_model.py --script   # ecrit seulement le script TMSL

Le script TMSL (createOrReplace) est ecrit dans deploy_model.tmsl.json, a cote de ce fichier.
Il peut aussi etre colle dans SSMS (connexion Analysis Services > Nouvelle requete XMLA).

Prerequis : la base DWH_MJCC chargee, et le compte du service SSAS
(NT Service\\MSOLAP$SSASTAB) autorise en lecture sur DWH_MJCC : le modele se connecte
au DWH avec ce compte (impersonateServiceAccount).

Variables d'environnement (facultatives) : MJCC_SSAS_SERVER, MJCC_SSAS_DATABASE, MJCC_TOM_DLL
(memes valeurs par defaut que ml_models/ml_common.py).
"""

import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIM = HERE / "SSAS_MJCC" / "Model.bim"
TMSL = HERE / "deploy_model.tmsl.json"

sys.path.insert(0, str(HERE.parents[2] / "ml_models"))
from ml_common import _find_tom_dll, refresh_ssas  # noqa: E402


def build_tmsl(database: str) -> str:
    bim = json.loads(BIM.read_text(encoding="utf-8-sig"))
    return json.dumps({
        "createOrReplace": {
            "object": {"database": database},
            "database": {
                "name": database,
                "compatibilityLevel": bim["compatibilityLevel"],
                "model": bim["model"],
            },
        }
    }, ensure_ascii=False, indent=2)


def deploy(server: str, dll: str) -> bool:
    script = f"""
$ErrorActionPreference = 'Stop'
Add-Type -Path '{dll}'
$tmsl = Get-Content -Raw -Encoding UTF8 -Path '{TMSL}'
$server = New-Object Microsoft.AnalysisServices.Tabular.Server
$server.Connect('{server}')
try {{
    $results = $server.Execute($tmsl)
    $errors = @()
    foreach ($r in $results) {{
        foreach ($m in $r.Messages) {{
            if ($m.GetType().Name -eq 'XmlaError') {{ $errors += $m.Description }}   # les avertissements ne bloquent pas
        }}
    }}
    if ($errors.Count -gt 0) {{ throw ($errors -join [Environment]::NewLine) }}
    Write-Host 'Modele deploye'
}} finally {{
    $server.Disconnect()
}}
"""
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                            capture_output=True, text=True)
    if result.returncode != 0:
        print(f"  [SSAS] Echec du deploiement : {result.stderr.strip() or result.stdout.strip()}")
        return False
    print(f"  [SSAS] {result.stdout.strip()}")
    return True


def main() -> int:
    server = os.environ.get("MJCC_SSAS_SERVER", r"localhost\SSASTAB")
    database = os.environ.get("MJCC_SSAS_DATABASE", "SSAS_MJCC_PROD")
    TMSL.write_text(build_tmsl(database), encoding="utf-8")
    print(f"Script TMSL ecrit : {TMSL}")
    if "--script" in sys.argv:
        return 0

    dll = _find_tom_dll()
    if not dll:
        print("Microsoft.AnalysisServices.Tabular.dll introuvable : definissez MJCC_TOM_DLL.")
        return 1
    print(f"Deploiement de '{database}' sur {server} ...")
    if not deploy(server, dll):
        return 1
    print("Process Full ...")
    return 0 if refresh_ssas() else 1


if __name__ == "__main__":
    sys.exit(main())
