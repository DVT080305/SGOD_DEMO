"""Rebuild stage one from the five immutable raw files into a fresh verified run."""
from pathlib import Path
from datetime import datetime, timedelta, timezone
import argparse, json, subprocess, sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"src"))
from sgod.utils.run_selection import publish_phase1

MARKERS={"REPORT","MANIFEST","CLEANING_PLAN","PROPOSAL","PHASE1_MANIFEST","PDF_REPORT"}

def run_step(command):
    found={}
    with subprocess.Popen(command,cwd=ROOT,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,
                          text=True,encoding="utf-8",errors="replace") as proc:
        for line in proc.stdout:
            print(line,end="",flush=True)
            key,sep,value=line.rstrip().partition(" ")
            if sep and key in MARKERS:
                found[key]=value
        code=proc.wait()
    if code:
        raise RuntimeError(f"Pipeline step failed with exit code {code}: {command[2]}")
    return found

def marker_path(found,key):
    if key not in found:
        raise ValueError(f"Step did not publish {key}")
    path=Path(found[key]).resolve(strict=True)
    if not path.is_relative_to(ROOT):
        raise ValueError("Published artifact is outside this project")
    return path

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config",type=Path,default=ROOT/"configs/phase1.json")
    parser.add_argument("--skip-report", action="store_true", help="Build training data without the optional Windows-font PDF report")
    args=parser.parse_args()
    cfg=json.loads(args.config.read_text(encoding="utf-8"))
    def call(script,*args):
        return run_step([sys.executable,"-B",str(ROOT/"scripts"/script),*map(str,args)])
    raw=call("audit_raw_data.py","--project-root",ROOT)
    raw_report=marker_path(raw,"REPORT")
    extra=[]
    document=cfg.get("requirements_document")
    req=(ROOT/document).resolve() if document else None
    if req is not None and req.is_file():
        extra=["--requirements-docx",req]
    duplicate=call("verify_shared_recording.py","--project-root",ROOT,"--audit-summary",raw_report,*extra)
    cleaning=marker_path(duplicate,"CLEANING_PLAN")
    interim=call("prepare_interim.py","--cleaning-plan",cleaning)
    interim_manifest=marker_path(interim,"MANIFEST")
    call("decompress_interim.py","--manifest",interim_manifest)
    temporal=call("analyze_temporal_distribution.py","--manifest",interim_manifest,
                  "--guard-seconds",cfg["guard_seconds_each_side"])
    proposal=marker_path(temporal,"PROPOSAL")
    stamp=datetime.now(timezone(timedelta(hours=7))).strftime("%Y%m%dT%H%M%S_%f")
    cfg["input_manifest"]=interim_manifest.relative_to(ROOT).as_posix()
    cfg["split_proposal"]=proposal.relative_to(ROOT).as_posix()
    config_path=ROOT/"configs"/("phase1_rebuild_"+stamp+".json")
    with config_path.open("x",encoding="utf-8") as handle:
        json.dump(cfg,handle,ensure_ascii=False,indent=2)
    built=call("prepare_phase1.py","--config",config_path)
    manifest=marker_path(built,"PHASE1_MANIFEST")
    call("prepare_phase1.py","--verify-manifest",manifest)
    publish_phase1(ROOT, manifest)
    print("COMPLETED_PHASE1_MANIFEST",manifest,flush=True)
    if not args.skip_report:
        pdf=call("build_phase1_report.py","--manifest",manifest,
                 "--output",ROOT/"docs"/("bao_cao_giai_doan_1_"+stamp+".pdf"))
        print("COMPLETED_PHASE1_PDF",marker_path(pdf,"PDF_REPORT"),flush=True)

if __name__=="__main__":
    main()
