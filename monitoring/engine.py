"""Pure incident state machine; repeated checks cannot accelerate notification timing."""
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
from uuid import uuid4
from monitoring.approval_policy import approved_recipients, cancel_pending


def iso(now):
    return datetime.fromtimestamp(now,timezone.utc).isoformat()


def initial():
    return {'version':1,'last_sample':None,'incident':None,'events':[],
            'budget_day':'','budget_used':0}


def observe(previous, healthy, affected, now):
    state=deepcopy(previous or initial())
    last=state['last_sample']
    # Runs/retries within three minutes aren't independent outage observations.
    if last is not None and now-last<180:
        return state
    gap=last is not None and now-last>1800
    state['last_sample']=now
    incident=state['incident']
    if healthy:
        if incident and incident.get('ended') is None:
            if not incident['owner_queued'] and not incident['users_queued']:
                state['incident']=None
                return state
            incident['bad']=0
            incident['bad_since']=None
            incident['good']=1 if gap else incident['good']+1
            if incident['good']>=2:
                incident['ended']=now
                cancel_pending(state,incident)
                # Never deliver a stale outage email once recovery is confirmed.
                for event in state['events']:
                    if event['incident']==incident['id'] and event['kind']=='outage' and event['status']=='queued':
                        event['status']='cancelled'
        elif incident and all(e['status']!='queued' for e in state['events']):
            state['incident']=None
        return state
    if incident is None or incident.get('ended') is not None:
        # A delayed recovery from an earlier incident is obsolete if service fails again.
        for event in state['events']:
            if event['kind']=='recovery' and event['status']=='queued':event['status']='cancelled'
        incident={'id':str(uuid4()),'started':now,'bad':0,'good':0,'ended':None,
                  'affected':list(affected),'bad_since':now,'owner_queued':False,'users_queued':False,'recovery_queued':False}
        state['incident']=incident
    if gap:
        incident['bad']=0
        if not incident['owner_queued']:incident['started']=now
    if incident['bad']==0:incident['bad_since']=now
    incident['bad']+=1
    incident['good']=0
    incident['affected']=sorted(set(incident['affected'])|set(affected))
    return state


def queue_event(state, incident, kind, recipient_id, email, owner):
    key=f"yomun-status/{incident['id']}/{kind}/{sha256(email.casefold().encode()).hexdigest()}"
    if any(e['key']==key for e in state['events']):
        return
    state['events'].append({'key':key,'incident':incident['id'],'kind':kind,
        'recipient_id':recipient_id,'email':email,'owner':owner,'status':'queued',
        'first_attempt':None,'created':incident['ended'] if kind=='recovery' else incident['started'],
        'affected':incident['affected'][:]})


def prepare_notifications(state, owner_email, subscribers, now, notify_users=False):
    incident=state['incident']
    if not incident:
        return
    if incident['ended'] is not None:
        if not incident['recovery_queued']:
            for event in state['events'][:]:
                if event['incident']==incident['id'] and event['kind']=='outage' and event['status']=='accepted':
                    queue_event(state,incident,'recovery',event['recipient_id'],event['email'],event['owner'])
            incident['recovery_queued']=True
        return
    duration=now-(incident.get('bad_since') if incident.get('bad_since') is not None else now)
    if incident['bad']>=2 and duration>=300 and not incident['owner_queued']:
        queue_event(state,incident,'outage','owner',owner_email,True)
        incident['owner_queued']=True
    eligible=approved_recipients(incident,subscribers)
    if notify_users and incident['bad']>=4 and duration>=900 and not incident['users_queued'] and incident.get('approval',{}).get('status')=='approved':
        for recipient in eligible:
            if recipient['email'].casefold()!=owner_email.casefold():
                queue_event(state,incident,'outage',recipient['user_id'],recipient['email'],False)
        for event in state['events']:
            if event['incident']==incident['id'] and not event['owner'] and event['kind']=='outage' and event['status']=='queued':
                event['content']=deepcopy(incident['approval']['content'])
        incident['users_queued']=True


def trim_history(state):
    # Retain queued work and current incident; settled historical notices need no PII retention.
    incident=state.get('incident')
    state['events']=[e for e in state['events'] if e['status']=='queued' or (incident and e['incident']==incident['id'])]
