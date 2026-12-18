"""Public reachability checks; response bodies and authentication data are never logged."""
import time
import httpx


def check(client, origin):
    results=[]
    auth_config=None
    for name,path in [('Website','/'),('Backend','/api/health'),('Account connection','/api/auth/config')]:
        started=time.monotonic()
        try:
            response=client.get(origin+path,follow_redirects=False)
            valid=response.status_code==200
            if valid and path=='/':valid='YOmun' in response.text and 'text/html' in response.headers.get('content-type','')
            elif valid:
                payload=response.json()
                if path.endswith('health'):valid=isinstance(payload,dict) and payload.get('status')=='ok'
                else:
                    valid=isinstance(payload,dict) and payload.get('mode')=='accounts' and isinstance(payload.get('publishableKey'),str) and payload['publishableKey'].startswith('sb_publishable_') and isinstance(payload.get('url'),str) and payload['url'].startswith('https://')
                    if valid:auth_config=payload
            results.append({'name':name,'ok':bool(valid),'status':response.status_code,'seconds':round(time.monotonic()-started,2)})
        except (httpx.HTTPError,ValueError,TypeError):
            results.append({'name':name,'ok':False,'status':None,'seconds':round(time.monotonic()-started,2)})
    if auth_config:
        started=time.monotonic()
        try:
            response=client.get(auth_config['url'].rstrip('/')+'/auth/v1/settings',headers={'apikey':auth_config['publishableKey']},follow_redirects=False)
            payload=response.json() if response.status_code==200 else None
            valid=response.status_code==200 and isinstance(payload,dict) and isinstance(payload.get('external'),dict)
            results.append({'name':'Authentication provider','ok':valid,'status':response.status_code,'seconds':round(time.monotonic()-started,2)})
        except (httpx.HTTPError,ValueError,TypeError):
            results.append({'name':'Authentication provider','ok':False,'status':None,'seconds':round(time.monotonic()-started,2)})
    return results


def sample(client, origin, sleep=time.sleep):
    results=check(client,origin)
    if all(r['ok'] for r in results):return results
    # Allow an idle free backend about a minute to wake before counting a failed sample.
    sleep(65)
    return check(client,origin)
