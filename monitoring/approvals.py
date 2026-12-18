"""Independent GitHub/manual owner control. No email is sent by this command."""
import argparse
from html import escape
import json
import os
from pathlib import Path
import sys
import time
from uuid import uuid4
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import httpx
from dotenv import load_dotenv
from monitoring.approval_policy import review,decide,ApprovalError,cancel_pending
from monitoring.engine import observe
from monitoring.probes import sample
from monitoring.runner import valid_email
from monitoring.store import LocalStore,SupabaseStore,Busy,StoreUnavailable


def control(store,client,identifier,action,actor,expected_actor,owner_email,origin,
            review_id=None,now=None,probe=sample):
    if not actor or not expected_actor or actor.casefold()!=expected_actor.casefold():
        raise ApprovalError('Only the configured service owner can use notification controls.')
    provided_now=now
    state=store.claim()
    try:
        results=probe(client,origin)
        healthy=all(result['ok'] for result in results)
        now=time.time() if provided_now is None else provided_now
        state=observe(state,healthy,[r['name'] for r in results if not r['ok']],now)
        incident=state.get('incident')
        if healthy and incident and incident['id']==identifier:
            cancel_pending(state,incident)
            return {'incident_id':identifier,'status':'cancelled','message':'Service is responding. No additional user outage emails will be approved.'}
        if action=='review':
            subscribers=[r for r in store.subscribers() if valid_email(r.get('email'))]
            result=review(state,identifier,subscribers,owner_email,origin,now)
        else:
            result=decide(state,identifier,review_id,action,actor,expected_actor,now,healthy)
        return result
    finally:
        store.save(state,release=True)


def write_summary(result,path):
    # No email addresses, auth links, subscriber IDs, or credentials go into public job summaries.
    lines=['## YOmun user notification review',
           '**Incident:** '+escape(result['incident_id']),
           '**Decision:** '+escape(result['status'])]
    if result.get('review_id'):
        lines+=['**Review ID:** `'+escape(result['review_id'])+'`',
                '**Eligible recipients reviewed:** '+str(result['recipient_count']),
                '**Subject:** '+escape(result['subject'] or ''),
                '### Message preview',escape(result['message'] or ''),
                'Choose **Run workflow** again with `approve` or `decline`, and paste this incident/review ID. '+
                'A pending review expires after 15 minutes. Approval never enables the global sending switches.']
    if result.get('message') and not result.get('review_id'):lines.append(escape(result['message']))
    Path(path).write_text('\n\n'.join(lines)+'\n')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live',action='store_true',help='Use live private state; requires the trusted owner workflow.')
    parser.add_argument('--env-file',type=Path)
    parser.add_argument('--state-file',type=Path,default=ROOT/'.private/service-monitor-preview.json')
    parser.add_argument('--action',choices=['review','approve','decline'],default=os.getenv('YOMUN_MONITOR_DECISION','review'))
    parser.add_argument('--incident',default=os.getenv('YOMUN_MONITOR_INCIDENT',''))
    parser.add_argument('--review-id',default=os.getenv('YOMUN_MONITOR_REVIEW_ID',''))
    parser.add_argument('--actor',default=os.getenv('GITHUB_ACTOR',''))
    args=parser.parse_args()
    if args.env_file:load_dotenv(args.env_file,override=False)
    expected=os.getenv('YOMUN_MONITOR_APPROVER','')
    owner=os.getenv('YOMUN_MONITOR_OWNER_EMAIL','')
    origin=os.getenv('YOMUN_MONITOR_ORIGIN','https://yomun.app').rstrip('/')
    if origin!='https://yomun.app':sys.exit('Owner approval currently supports the reviewed production origin only.')
    if not valid_email(owner):sys.exit('Configure the private service-owner email first.')
    if args.live:
        if os.getenv('YOMUN_MONITOR_ENABLED')!='true':sys.exit('Live monitoring is disabled.')
        if args.action=='approve' and (os.getenv('YOMUN_MONITOR_NOTIFY_USERS')!='true' or os.getenv('YOMUN_MONITOR_PREFERENCES_READY')!='true'):
            sys.exit('Subscriber sending is still disabled. Release the preference settings and enable its reviewed switches before approving user emails.')
        if os.getenv('GITHUB_EVENT_NAME')!='workflow_dispatch' or os.getenv('GITHUB_REF')!='refs/heads/'+os.getenv('YOMUN_MONITOR_DEFAULT_BRANCH',''):
            sys.exit('Live decisions require the trusted default-branch manual owner workflow.')
    try:
        with httpx.Client(timeout=12) as client:
            if args.live:
                url=os.getenv('SUPABASE_URL','');key=os.getenv('SUPABASE_SECRET_KEY','')
                if not url.startswith('https://') or not key.startswith('sb_secret_'):sys.exit('Private monitor-state credentials are required.')
                store=SupabaseStore(client,url,key,'yomun-production',str(uuid4()))
            else:store=LocalStore(args.state_file)
            result=control(store,client,args.incident,args.action,args.actor,expected,owner,origin,args.review_id)
        if os.getenv('GITHUB_STEP_SUMMARY'):write_summary(result,os.environ['GITHUB_STEP_SUMMARY'])
        print(json.dumps(result))
    except ApprovalError as error:
        print(str(error),file=sys.stderr);return 1
    except Busy:
        print('Another monitor operation is running. Retry the same decision; it was not applied.',file=sys.stderr);return 1
    except (StoreUnavailable,httpx.HTTPError,ValueError,OSError,KeyError,TypeError):
        print('Could not review or record a decision. No user notification was approved; private details withheld.',file=sys.stderr);return 1
    return 0

if __name__=='__main__':raise SystemExit(main())
