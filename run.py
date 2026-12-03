import argparse
from backend.server import main
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--port',type=int,default=18765);p.add_argument('--open',action='store_true');args=p.parse_args();main(args.port,args.open)
