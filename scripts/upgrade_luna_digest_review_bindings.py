"""Explicitly upgrade a stopped feed, retaining original failed review receipts."""
import argparse
import fcntl
from pathlib import Path

from agent.paths import ROOT,local_path,read_json,write_json,sha256
from agent.luna_digest_autopilot import implementation,upgrade_review_bindings


def upgrade(feed_dir):
    folder=local_path(feed_dir,must_exist=False)
    with (folder/'.feed.lock').open('a+') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if (folder/'feed.sha256').read_text().strip()!=sha256(folder/'feed.json'):raise ValueError('Feed checkpoint mismatch')
        state=read_json(folder/'feed.json');old=sha256(folder/'feed.json')
        archive=folder/'upgrades'/old[:16];archive.mkdir(parents=True,exist_ok=True);write_json(archive/'original-feed.json',state)
        results=[]
        for doc in state['documents'].values():results.append(upgrade_review_bindings(ROOT/doc['job']))
        state['identity']['implementation']={**implementation(),'agent/luna_digest_auto_feed.py':sha256(ROOT/'agent/luna_digest_auto_feed.py')}
        write_json(folder/'feed.json',state);(folder/'feed.sha256').write_text(sha256(folder/'feed.json')+'\n')
        write_json(archive/'upgrade.json',{'jobs':results,'new_model_calls':0});return results


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('feed');a=p.parse_args();print(upgrade(a.feed))
