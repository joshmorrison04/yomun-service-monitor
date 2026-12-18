"""Independent scheduled runner. Dry-run is the default; live sends require --send."""
import argparse
from datetime import datetime, timezone
import json
import os
import re
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import httpx
from dotenv import load_dotenv
from monitoring.engine import observe,prepare_notifications,trim_history
from monitoring.emails import send,render
from monitoring.approval_policy import authorizes
from monitoring.probes import sample
from monitoring.store import LocalStore,SupabaseStore,StoreUnavailable,Busy


def valid_email(email):
    return isinstance(email,str) and len(email)<=254 and bool(re.fullmatch(r'[^@\s<>]+@[^@\s<>]+\.[^@\s<>]+',email))


def run_cycle(store,client,owner_email,api_key,origin,notify_users=False,dry_run=True,now=None,daily_limit=40,probe=sample,pace=time.sleep,approver_login=None,review_repository=None):
    now=time.time() if now is None else now
    state=store.claim()
    try:
        results=probe(client,origin)
        healthy=all(result['ok'] for result in results)
        state=observe(state,healthy,[r['name'] for r in results if not r['ok']],now)
        subscribers=store.subscribers() if notify_users else []
        allowed={entry['user_id']:entry['email'] for entry in subscribers if valid_email(entry.get('email'))}
        if not healthy or (state['incident'] and state['incident']['ended'] is not None):
            prepare_notifications(state,owner_email,[{'user_id':key,'email':value} for key,value in allowed.items()],now,notify_users)
        trim_history(state)
        day=datetime.fromtimestamp(now,timezone.utc).date().isoformat()
        if state['budget_day']!=day:state['budget_day']=day;state['budget_used']=0
        # Commit incident IDs and payload snapshots BEFORE asking the mail provider to send.
        store.save(state)
        counts={'accepted':0,'queued':0,'cancelled':0,'expired':0}
        delivery_error=False
        for event in state['events']:
            if event['status']!='queued':continue
            if not authorizes(state,event,approver_login):
                event['status']='cancelled';counts['cancelled']+=1;store.save(state);continue
            if (healthy and event['kind']=='outage') or (not healthy and event['kind']=='recovery'):
                counts['queued']+=1;continue
            authorized=(event['email'].casefold()==owner_email.casefold() if event['owner'] else notify_users and allowed.get(event['recipient_id'])==event['email'])
            if not authorized:event['status']='cancelled';counts['cancelled']+=1;store.save(state);continue
            # Uncertain send retries are bounded by Resend's 24-hour idempotency window.
            if event['first_attempt'] is not None and now-event['first_attempt']>=23*3600:
                event['status']='expired';counts['expired']+=1;delivery_error=True;store.save(state);continue
            if dry_run or state['budget_used']>=daily_limit:
                counts['queued']+=1;continue
            if 'content' not in event:
                if event['owner'] and event['kind']=='outage' and review_repository:
                    event['review_repository']=review_repository
                subject,html,text=render(event,origin)
                event['content']={'subject':subject,'html':html,'text':text}
            event['first_attempt']=event['first_attempt'] if event['first_attempt'] is not None else now
            state['budget_used']+=1
            store.save(state)
            try:
                event['provider_id']=send(client,api_key,event,origin)
                event['status']='accepted';counts['accepted']+=1
                store.save(state)
                pace(.6)
            except (httpx.HTTPError,ValueError):
                # Preserve the same body/key for retry, never log addresses/provider response bodies.
                delivery_error=True;store.save(state);break
        return {'healthy':healthy,'checks':results,'delivery':counts,'delivery_error':delivery_error,'dry_run':dry_run}
    finally:
        store.save(state,release=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--send',action='store_true',help='Actually send notifications; default is a local dry-run.')
    parser.add_argument('--env-file',type=Path,help='Optional private environment file, never committed.')
    parser.add_argument('--state-file',type=Path,default=ROOT/'.private/service-monitor-preview.json')
    args=parser.parse_args()
    if args.env_file:load_dotenv(args.env_file,override=False)
    owner=os.getenv('YOMUN_MONITOR_OWNER_EMAIL','')
    origin=os.getenv('YOMUN_MONITOR_ORIGIN','https://yomun.app').rstrip('/')
    parts=urlsplit(origin)
    if parts.scheme!='https' or not parts.hostname or parts.username or parts.password or parts.path or parts.query or parts.fragment:
        sys.exit('Use an HTTPS application origin without credentials, path, or query.')
    if not valid_email(owner):sys.exit('Set YOMUN_MONITOR_OWNER_EMAIL privately to the service owner’s email.')
    key=os.getenv('RESEND_API_KEY','')
    if args.send and not key:sys.exit('RESEND_API_KEY is required for sending.')
    if args.send and os.getenv('YOMUN_MONITOR_ENABLED')!='true':sys.exit('Live monitoring is disabled. Explicit activation is required.')
    notify_users=os.getenv('YOMUN_MONITOR_NOTIFY_USERS')=='true'
    approver=os.getenv('YOMUN_MONITOR_APPROVER','')
    if notify_users and not approver:sys.exit('Configure the owner approval identity before enabling subscriber sends.')
    # Subscriber emails remain blocked until the preference UI is reviewed/released.
    if notify_users and os.getenv('YOMUN_MONITOR_PREFERENCES_READY')!='true':sys.exit('Subscriber sending requires the released preferences UI.')
    try:limit=int(os.getenv('YOMUN_MONITOR_DAILY_LIMIT','40'))
    except ValueError:sys.exit('Daily monitor email limit must be an integer.')
    if not 1<=limit<=80:sys.exit('Daily monitor email limit must be between 1 and 80.')
    try:
        with httpx.Client(timeout=12) as client:
            if args.send:
                url=os.getenv('SUPABASE_URL','');secret=os.getenv('SUPABASE_SECRET_KEY','')
                if not url.startswith('https://') or not secret.startswith('sb_secret_'):sys.exit('Private monitor state credentials are required.')
                store=SupabaseStore(client,url,secret,'yomun-production',str(uuid4()))
            else:store=LocalStore(args.state_file)
            try:
                result=run_cycle(store,client,owner,key,origin,notify_users,dry_run=not args.send,daily_limit=limit,approver_login=approver,review_repository=os.getenv('YOMUN_MONITOR_REPOSITORY'))
            except StoreUnavailable:
                # State itself can fail (e.g. a Supabase outage). Best-effort owner diagnostic,
                # with a stable once-daily key; never send an unverified outage claim to users.
                if args.send:
                    day=datetime.now(timezone.utc).date().isoformat()
                    diagnostic={'key':'yomun-monitor-state/'+day,'email':owner,'owner':True,'kind':'monitor_problem','created':int(datetime.now(timezone.utc).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()),'affected':['Monitor state unavailable']}
                    send(client,key,diagnostic,origin)
                raise
            print(json.dumps(result))
            if result['delivery_error']:return 1
    except Busy:
        print('Another monitor run owns the state lease; skipped.')
    except (StoreUnavailable,httpx.HTTPError,ValueError,OSError,KeyError,TypeError):
        print('Monitoring could not complete. Check private configuration/state and sending access; sensitive details withheld.',file=sys.stderr)
        return 1
    return 0

if __name__=='__main__':raise SystemExit(main())
