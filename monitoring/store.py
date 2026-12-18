"""Durable private incident/outbox state, independent of Render's filesystem."""
import json
import os
from pathlib import Path
import httpx
from monitoring.engine import initial

class Busy(Exception):pass
class StoreUnavailable(Exception):pass

class LocalStore:
    def __init__(self,path):self.path=Path(path)
    def claim(self):
        # Local preview only; never use it for multiple live schedulers.
        return json.loads(self.path.read_text()) if self.path.exists() else initial()
    def save(self,state,release=False):
        self.path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        temporary=self.path.with_suffix('.tmp')
        fd=os.open(temporary,os.O_CREAT|os.O_WRONLY|os.O_TRUNC,0o600)
        with os.fdopen(fd,'w') as file:json.dump(state,file)
        temporary.replace(self.path)
    def subscribers(self):return []

class SupabaseStore:
    def __init__(self,client,url,key,identifier,run):
        self.client=client;self.url=url.rstrip('/');self.headers={'apikey':key};self.identifier=identifier;self.run=run
    def rpc(self,name,values):
        try:
            response=self.client.post(self.url+'/rest/v1/rpc/'+name,headers=self.headers,json=values)
            response.raise_for_status()
            return response.json()
        except (httpx.HTTPError,ValueError):raise StoreUnavailable('Monitor state could not be accessed.') from None
    def claim(self):
        result=self.rpc('claim_service_monitor',{'p_id':self.identifier,'p_run':self.run})
        if not isinstance(result,dict) or not isinstance(result.get('claimed'),bool):raise StoreUnavailable('Unexpected state response.')
        if not result['claimed']:raise Busy()
        state=result.get('data') or initial()
        if state.get('version')!=1:raise StoreUnavailable('Unrecognized monitor state version.')
        return state
    def save(self,state,release=False):
        saved=self.rpc('save_service_monitor',{'p_id':self.identifier,'p_run':self.run,'p_data':state,'p_release':release})
        if saved is not True:raise StoreUnavailable('Monitor state lease was lost.')
    def subscribers(self):
        rows=self.rpc('service_monitor_recipients',{})
        if not isinstance(rows,list):raise StoreUnavailable('Unexpected subscriber response.')
        return rows
