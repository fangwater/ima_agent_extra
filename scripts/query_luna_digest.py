"""Create the exact JSON query view for one durable job; no AI or DB writes."""
import argparse
from agent.luna_digest_index_views import publish

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('job');args=parser.parse_args()
    print(publish(args.job))
