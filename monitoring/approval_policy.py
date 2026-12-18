"""Per-incident owner decisions. Review IDs scope a decision; they are NOT login tokens."""
from hashlib import sha256
import hmac
import json
from uuid import UUID,uuid4
from monitoring.emails import render

REVIEW_TTL=15*60

class ApprovalError(ValueError):pass


def current_incident(state,identifier):
    try:identifier=str(UUID(identifier))
    except (TypeError,ValueError,AttributeError):raise ApprovalError('Use the incident ID from the owner notice.') from None
    incident=state.get('incident')
    if not incident or incident['id']!=identifier or incident.get('ended') is not None:
        raise ApprovalError('This incident is no longer active. No user notice was approved.')
    if not incident.get('owner_queued'):
        raise ApprovalError('The outage has not yet met the owner-alert threshold.')
    return incident


def content_digest(content):
    return sha256(json.dumps(content,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def review(state,identifier,subscribers,owner_email,origin,now):
    incident=current_incident(state,identifier)
    approval=incident.get('approval',{})
    if approval.get('status') in ('approved','declined'):
        raise ApprovalError('A decision has already been recorded for this incident.')
    recipients={entry['user_id']:entry['email'] for entry in subscribers if entry['email'].casefold()!=owner_email.casefold()}
    subject,html,text=render({'kind':'outage','owner':False,'created':incident['started'],'affected':[]},origin)
    content={'subject':subject,'html':html,'text':text}
    incident['approval']={'status':'pending','review_id':str(uuid4()),'reviewed_at':now,
        'expires_at':now+REVIEW_TTL,'content':content,'content_digest':content_digest(content),
        'recipients':recipients}
    return summary(incident)


def summary(incident):
    approval=incident.get('approval',{})
    return {'incident_id':incident['id'],'status':approval.get('status','pending'),
        'review_id':approval.get('review_id'),'expires_at':approval.get('expires_at'),
        'recipient_count':len(approval.get('recipients',{})),
        'subject':approval.get('content',{}).get('subject'),
        'message':approval.get('content',{}).get('text')}


def decide(state,identifier,review_id,decision,actor,expected_actor,now,healthy):
    # The external workflow also restricts actor + branch before exposing secrets.
    if not actor or not expected_actor or actor.casefold()!=expected_actor.casefold():
        raise ApprovalError('Only the configured service owner can decide user notifications.')
    if decision not in ('approve','decline'):raise ApprovalError('Choose approve or decline.')
    incident=current_incident(state,identifier)
    approval=incident.get('approval',{})
    if not review_id or not hmac.compare_digest(str(approval.get('review_id','')),str(review_id)):
        raise ApprovalError('Review this incident again before deciding; the review ID does not match.')
    if healthy:
        cancel_pending(state,incident)
        return summary(incident)
    # Repeated identical decisions are idempotent, never a second fan-out.
    expected='approved' if decision=='approve' else 'declined'
    if approval.get('status')==expected and approval.get('decided_by')==actor.casefold():return summary(incident)
    if approval.get('status') in ('approved','declined'):
        raise ApprovalError('The incident already has a final decision.')
    if approval.get('status')!='pending' or now>approval.get('expires_at',0):
        raise ApprovalError('This review expired or was cancelled. Review the current incident again.')
    if not approval.get('content') or approval.get('content_digest')!=content_digest(approval['content']):
        raise ApprovalError('The reviewed message changed; review it again.')
    approval.update(status=expected,decided_by=actor.casefold(),decided_at=now)
    if decision=='decline':
        cancel_user_queue(state,incident['id'])
    return summary(incident)


def cancel_user_queue(state,identifier):
    for event in state['events']:
        if event['incident']==identifier and event['kind']=='outage' and not event['owner'] and event['status']=='queued':event['status']='cancelled'


def cancel_pending(state,incident):
    approval=incident.get('approval')
    if approval and approval.get('status') in ('pending','approved'):approval['status']='cancelled'
    cancel_user_queue(state,incident['id'])


def approved_recipients(incident,current_subscribers):
    approval=incident.get('approval',{})
    if incident.get('ended') is not None or approval.get('status')!='approved':return []
    approved=approval.get('recipients',{})
    return [entry for entry in current_subscribers if approved.get(entry['user_id'])==entry['email']]


def authorizes(state,event,approver):
    if event['owner'] or event['kind']=='recovery':return True
    incident=state.get('incident')
    if not incident or event['incident']!=incident['id'] or incident.get('ended') is not None:return False
    approval=incident.get('approval',{})
    return bool(approver and approval.get('status')=='approved'
        and approval.get('decided_by')==approver.casefold()
        and approval.get('recipients',{}).get(event['recipient_id'])==event['email']
        and event.get('content')==approval.get('content')
        and content_digest(event['content'])==approval.get('content_digest'))
