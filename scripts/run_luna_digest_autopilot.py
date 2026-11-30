"""Drain a configured incremental feed through checkpoints without AI routing."""
import argparse
import json
from pathlib import Path
import time

from agent.luna_digest_auto_feed import cycle
from agent.paths import ROOT,local_path,read_json,write_json


def drain(config_path):
    config=read_json(local_path(config_path))
    expected={'output','keywords','max_documents','total_call_limit','calls_per_cycle','apply','max_cycles','max_seconds'}
    if set(config)!=expected:raise ValueError('Unexpected fixed runner configuration')
    if type(config['max_cycles']) is not int or not 1<=config['max_cycles']<=256:raise ValueError('Invalid cycle cap')
    if type(config['max_seconds']) is not int or not 30<=config['max_seconds']<=7200:raise ValueError('Invalid wall-clock cap')
    if type(config['calls_per_cycle']) is not int or not 1<=config['calls_per_cycle']<=8:raise ValueError('Invalid cycle call budget')
    started=time.monotonic();results=[]
    for i in range(config['max_cycles']):
        if time.monotonic()-started>=config['max_seconds']:break
        result=cycle(config['output'],keywords=config['keywords'],max_documents=config['max_documents'],
            total_call_limit=config['total_call_limit'],max_new_calls=config['calls_per_cycle'],apply=config['apply'])
        results.append(result)
        print(json.dumps({'cycle':i+1,**result},ensure_ascii=False),flush=True)
        write_json(local_path(config['output'],must_exist=False)/'driver-status.json',{
            'cycles':len(results),'last':result,'elapsed_seconds':round(time.monotonic()-started,2),
            'ai_routing_calls':0,'max_total_calls':config['total_call_limit']})
        if result['new_call_reservations']==0 or result['total_call_reservations']>=config['total_call_limit']:break
    return results


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('config');a=p.parse_args();drain(a.config)
