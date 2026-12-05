import argparse
from backend.server import main
if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=18765)
    parser.add_argument('--open',action='store_true')
    parser.add_argument('--alias-port',type=int,action='append',default=[])
    args=parser.parse_args()
    main(args.port,args.open,args.alias_port)
