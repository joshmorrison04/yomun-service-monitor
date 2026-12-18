"""Branded operational email payloads, with stable bodies for idempotent retries."""
from datetime import datetime, timezone
from html import escape
from pathlib import Path
import httpx
import re

ROOT=Path(__file__).resolve().parents[1]
SENDER='YOmun <noreply@mail.yomun.app>'


def render(event, origin='https://yomun.app'):
    if event['kind']=='monitor_problem':
        subject='YOmun monitoring needs attention'
        message='The independent monitor could not access its saved state. It cannot reliably track outage notifications until that connection is restored. This does not by itself confirm an application outage.'
        timestamp=datetime.fromtimestamp(event['created'],timezone.utc).strftime('%B %d, %Y at %H:%M UTC')
        html=(ROOT/'emails/service/layout.html').read_text()
        values={'SUBJECT':subject,'TITLE':'Monitoring needs attention.','MESSAGE':message,'TIME':timestamp,'DETAIL':'','FOOTER':'This diagnostic was sent to the YOmun service owner.','APP_URL':origin}
        for key,value in values.items():html=html.replace('[['+key+']]',escape(value,quote=True))
        return subject,html,message+'\n'+origin
    recovered=event['kind']=='recovery'
    subject='YOmun is available again' if recovered else 'YOmun is temporarily unavailable'
    title='You can return to YOmun.' if recovered else 'A quick service update.'
    message=('Access to YOmun has been restored. You can try signing in and using the app again.' if recovered else
        'YOmun is experiencing a service interruption. You may have trouble signing in or using the app. Please try again later. We’ll send another notice when access is restored.')
    timestamp=datetime.fromtimestamp(event['created'],timezone.utc).strftime('%B %d, %Y at %H:%M UTC')
    detail=''
    if event['owner']:
        detail='<p style="margin:16px 0;font-size:14px;line-height:24px;color:#63735c;">Affected checks: '+escape(', '.join(event['affected']))+'.</p>'
    approval_text=''
    if event['owner'] and not recovered:
        identifier=event.get('incident')
        approval_text=' User outage emails will wait for your approval.'
        detail+='<p style="font-size:14px;line-height:24px;color:#63735c">User outage emails will wait for your approval.</p>'
        if identifier:
            detail+='<p style="font-size:13px;color:#63735c">Incident ID: '+escape(identifier)+'</p>'
            approval_text+=' Incident ID: '+identifier+'.'
        repository=event.get('review_repository','')
        if re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',repository):
            url='https://github.com/'+repository+'/actions/workflows/service-notification-approval.yml'
            detail+='<p><a href="'+escape(url,quote=True)+'" style="color:#234a37;font-weight:600">Review user notification</a></p>'
            approval_text+=' Review user notification: '+url
    footer=('This operational notice was sent to the YOmun service owner.' if event['owner'] else
        'This is a YOmun service-status notice. You can turn off service emails in your YOmun account settings.')
    values={'SUBJECT':subject,'TITLE':title,'MESSAGE':message,'TIME':timestamp,'DETAIL':detail,'FOOTER':footer,'APP_URL':origin}
    html=(ROOT/'emails/service/layout.html').read_text()
    for key,value in values.items():html=html.replace('[['+key+']]',value if key=='DETAIL' else escape(value,quote=True))
    text=f'{title}\n\n{message}{approval_text}\n\n{timestamp}\n\nOpen YOmun: {origin}\n\n{footer}'
    return subject,html,text


def send(client, api_key, event, origin='https://yomun.app'):
    content=event.get('content')
    if content:
        subject,html,text=content['subject'],content['html'],content['text']
    else:subject,html,text=render(event,origin)
    response=client.post('https://api.resend.com/emails',
        headers={'Authorization':'Bearer '+api_key,'Idempotency-Key':event['key']},
        json={'from':SENDER,'to':[event['email']],'subject':subject,'html':html,'text':text})
    response.raise_for_status()
    identifier=response.json().get('id')
    if not isinstance(identifier,str) or not identifier:raise ValueError('Missing email acceptance identifier')
    return identifier
