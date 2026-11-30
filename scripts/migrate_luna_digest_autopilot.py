"""Create a versioned successor without editing/retrying the original job."""
import argparse
import json
from agent.luna_digest_auto_migrate import fork,carry

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('source');p.add_argument('output')
    p.add_argument('--additional-calls',required=True,type=int);p.add_argument('--carry',action='store_true');p.add_argument('--reason');a=p.parse_args()
    result=carry(a.source,a.output,additional_calls=a.additional_calls,reason=a.reason) if a.carry else fork(a.source,a.output,additional_calls=a.additional_calls)
    print(json.dumps(result,ensure_ascii=False))
