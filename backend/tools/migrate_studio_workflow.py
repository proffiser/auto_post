"""Run with --apply --backup /path/to/nonempty-backup; defaults to read-only."""
import argparse,asyncio,json
from pathlib import Path
from app.db.base import SessionMaker
from app.services.studio_workflow_migration import migrate


async def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--backup',type=Path)
    parser.add_argument('--report',type=Path,required=True)
    args=parser.parse_args()
    if args.apply and (not args.backup or not args.backup.is_file() or args.backup.stat().st_size==0):
        parser.error('A verified nonempty database backup is required for --apply')
    async with SessionMaker() as session:
        report=await migrate(session,apply=args.apply)
    args.report.parent.mkdir(parents=True,exist_ok=True)
    args.report.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='flows'}))


if __name__=='__main__':asyncio.run(main())
