import argparse
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import random
import traceback

import pandas as pd

from .config_loader import load,variants,ROOT
from .data_loader import session,diagnose
from .schema_adapter import Missing
from .options_engine import Market,execute,simulate,MIN
from .strategies import (ema5_bb,short_strangle,orb_option_sell,iv_regime_mr,
                         expiry_day_decay,stock_extreme_fade)
from .strategies.base import StrategyResult,Signal,SkipRecord
from .audit_spotcheck import sample,receipt
from .synthetic import generate
from .reporting import report,finish

MODULES = {mod.__name__.split('.')[-1]:mod for mod in
           (ema5_bb,short_strangle,orb_option_sell,iv_regime_mr,expiry_day_decay,stock_extreme_fade)}


def smoke(name,cfg):
    # Keep smoke tests manageable while exercising each strategy.
    g = cfg['grid']
    if name=='ema5_bb':
        cfg['frames'] = {'5m':cfg['frames']['5m']}
        g.update(bb_length=[10,20],strike=['atm','delta0.30'],exit=['r2','ema5_touch'],stop_mode=['touch'])
    elif name=='iv_regime_mr':
        g.update(lookback=[2],percentile=[60,25])
    elif name=='short_strangle':
        g.update(time=['09:20'],strike=['atm','steps1'],hard_sl=[1.5],exit=['credit0.5'])
    elif name=='expiry_day_decay':
        g.update(time=['09:20','13:00'],eod=['14:30','15:15'])
    return cfg


def benchmark(m,r,p,seed):
    for row in list(r.trades):
        t = row['entry_ts_ist']
        rng = random.Random(f"{seed}/{row['trade_id']}")
        offsets = list(range(1,30-t.minute%30))
        rng.shuffle(offsets)
        for offset in offsets[:1]:
            u = t+offset*MIN
            if u not in m.spot.index or row['entry_delta'] is None:
                continue
            a = dict(high=row['alert_high'],low=row['alert_low'],ema5=row['alert_ema5'],
                     mid=(row['alert_bb_upper']+row['alert_bb_lower'])/2)
            s = Signal(u,u,row['direction'],a['high' if row['direction']=='CE' else 'low'],a)
            params = p|dict(strike='delta'+str(abs(row['entry_delta'])))
            try:
                e,_,_,q,_ = m.select(s,params,m.spot.at[u,'open'])
                if e!=row['expiry_date'] or abs(q.delta-row['entry_delta'])>.05:
                    continue
                control = execute(m,s,params,r,'random').fields
                control['matched_id'] = row['trade_id']
                control['trade_id'] += '-'+row['trade_id']
                control['alert_ema5'] = None
                r.trades.append(control)
                break
            except Missing as err:
                r.log(err.ts or u,err.code,'random '+str(err))
                break
        else:
            r.log(t,'MISSING_GREEKS' if row['entry_delta'] is None else 'NO_RANDOM_MATCH','random')


def audit(path,name,df,markets,seed):
    folder = path/'audit_samples'
    folder.mkdir(exist_ok=True)
    lines = ['# '+name+' manual checks (IST)']
    if len(df):
        options = df[df.stage=='options']
        for row in sample(options if len(options) else df,seed).itertuples():
            lines.append(receipt(markets[row.symbol],row))
    if len(lines)==1:
        lines.append('No completed trades.')
    dest = folder/f'{name}_5_random_trades.md'
    temp = dest.with_suffix('.tmp')
    temp.write_text('\n'.join(lines))
    temp.replace(dest)


def paths(root,bucket):
    if bucket in ('all','NIFTY50','BANKNIFTY'):
        for symbol in ('NIFTY50','BANKNIFTY'):
            if bucket in ('all',symbol):
                yield root/symbol
    if bucket in ('all','stock'):
        yield from sorted(x for x in (root/'stocks').glob('*') if x.is_dir())


class Markets:
    """Retain at most one bucket across grid runs and audit draws."""

    def __init__(self,db,buckets,c,spot_only):
        self.db,self.cfg,self.spot_only = db,c,spot_only
        self.paths = {b.name:b for b in buckets}
        self.current = None

    def __getitem__(self,symbol):
        if self.current is None or self.current.symbol!=symbol:
            if self.current is not None:
                self.current.clear()
            self.current = Market(self.db,self.paths[symbol],self.cfg,self.spot_only)
        return self.current


def run(args,root,path,c,db):
    names = list(MODULES) if args.strategy=='all' else [args.strategy]
    if args.mode=='stage0':
        names = ['ema5_bb']
    buckets = list(paths(root,args.bucket))
    if args.mode=='check-schema':
        for bucket in buckets:
            if not any((bucket/'options').glob('expiry=*.parquet')):
                print(bucket,'NO_OPTION_FILES')
            for f in [bucket/'spot_1m.parquet',*sorted((bucket/'options').glob('expiry=*.parquet'))]:
                try:
                    diagnose(db,f,c,f.parent.name=='options')
                except Exception as err:
                    print(f,getattr(err,'code','SCHEMA_ERROR'),err)
        return
    path.mkdir(parents=True,exist_ok=True)
    summaries,events,frames = [],[],{}
    ranks = None
    all_dates = set()
    markets = Markets(db,buckets,c,args.mode=="stage0")
    failures = {}
    for bucket in buckets:
        try:
            m = markets[bucket.name]
            all_dates.update(m.spot.index.normalize().unique().date)
        except Exception as err:
            failures[bucket.name] = err
    dates = sorted(all_dates)
    c['split'] = str(c.get('is_end_date') or (dates[max(0,int(len(dates)*.6)-1)] if dates else 'unknown'))
    for name in names:
        print('Running',name,flush=True)
        if args.audit_only:
            file = path/name/'trades.parquet'
            if file.exists():
                audit(path,name,pd.read_parquet(file),markets,args.seed)
            continue
        cfg = load(name,args.config if args.config and args.strategy!='all' else None)
        if args.mode=='synthetic' and not args.config:
            cfg = smoke(name,cfg)
        configs = {f'{name}-{i:04}':p for i,p in enumerate(variants(cfg))}
        if args.mode=='stage0':
            # Strike and credit exits are option-only parameters.
            cfg['grid'].pop('strike',None)
            cfg['grid']['exit'] = [v for v in cfg['grid']['exit'] if not v.startswith('credit')]
            configs = {f'{name}-{i:04}':p for i,p in enumerate(variants(cfg))}
        strategies = []
        skips = []
        for bucket in buckets:
            stock = bucket.parent.name=='stocks'
            if stock!=(name=='stock_extreme_fade') or (name=='expiry_day_decay' and bucket.name!='NIFTY50'):
                continue
            if bucket.name in failures:
                err = failures[bucket.name]
                skips.append(SkipRecord(getattr(err,'code','SCHEMA_ERROR'),bucket.name,None,name,'all',str(err)))
                continue
            m = markets[bucket.name]
            gaps = m.spot[~m.spot[['open','high','low','close']].notna().all(axis=1)]
            for ts in gaps.index:
                skips.append(SkipRecord('MISSING_SPOT_BAR',m.symbol,ts,name,'all','Null or invalid OHLC'))
            for day,group in m.spot.groupby(m.spot.index.normalize()):
                if len(group)<375:
                    expected = pd.date_range(day+555*MIN,periods=375,freq='min')
                    for missing in expected.difference(group.index):
                        skips.append(SkipRecord('MISSING_SPOT_BAR',m.symbol,missing,name,'all','Absent minute'))
            if args.mode!='stage0' and not m.files:
                skips.append(SkipRecord('NO_OPTION_FILES',m.symbol,m.spot.index[0],name,'all','No expiries'))
            spot_seen = set()
            for key,p in configs.items():
                stages = ['spot'] if args.mode=='stage0' else (['spot','options'] if name=='ema5_bb' else ['options'])
                for stage in stages:
                    if stage=='spot':
                        signature = str({k:v for k,v in p.items() if k!='strike'})
                        if signature in spot_seen or p.get('exit','').startswith('credit'):
                            continue
                        spot_seen.add(signature)
                    result = StrategyResult(name,m.symbol,key)
                    try:
                        simulate(m,MODULES[name].signals,p,result,stage)
                        if stage=='options' and p.get('benchmark'):
                            benchmark(m,result,p,args.seed)
                    except Missing as err:
                        result.log(err.ts,err.code,str(err))
                    except Exception as err:
                        result.log(None,'VARIANT_ERROR',traceback.format_exc())
                        print('Variant error',key,err)
                    strategies.extend(result.trades)
                    skips.extend(result.skips)
            m.clear()
        if not strategies and not skips:
            skips.append(SkipRecord('NO_SIGNALS_OR_BUCKETS',args.bucket,None,name,'all','No eligible inputs'))
        df = pd.DataFrame(strategies)
        del strategies
        if len(df):
            df['is_oos'] = df.entry_ts_ist.dt.strftime('%Y-%m-%d')>c['split']
        score,log,rank = report(path,name,df,skips,configs,cfg['grid'],dates,c)
        if name=='ema5_bb':
            ranks = rank
        if name in ('ema5_bb','short_strangle'):
            keep = ['stage','net_pct','direction','expiry_regime','is_oos','trade_id','matched_id','dte_at_entry']
            frames[name] = df.reindex(columns=keep)
        summaries.append(score)
        events.append(log)
        audit(path,name,df,markets,args.seed)
    if not args.audit_only:
        finish(path,summaries,events,frames,ranks,c)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--mode',required=True,choices=['synthetic','stage0','full','check-schema'])
    parser.add_argument('--strategy',default='all',choices=['all',*MODULES])
    parser.add_argument('--bucket',default='all',choices=['all','NIFTY50','BANKNIFTY','stock'])
    parser.add_argument('--seed',type=int,default=42)
    parser.add_argument('--config',type=Path)
    parser.add_argument('--audit-only',action='store_true')
    parser.add_argument('--run-id')
    args = parser.parse_args()
    base = ROOT/'results'
    if args.run_id and (Path(args.run_id).name!=args.run_id or args.run_id in ('.','..')):
        parser.error('Invalid run ID')
    existing = sorted(base.glob(args.mode+'-*'))
    if args.audit_only and not args.run_id and not existing:
        parser.error('No previous run')
    path = base/args.run_id if args.run_id else (existing[-1] if args.audit_only else
           base/(args.mode+'-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f')))
    if path.exists() and not args.audit_only:
        parser.error('Run ID already exists')
    cfg = load(path=args.config if args.strategy=='all' else None)
    synthetic = args.mode=='synthetic'
    cfg['mode'] = args.mode
    cfg['description'] = ('Synthetic smoke grid. Invented data only.' if synthetic else 'Historical simulation.')
    with TemporaryDirectory() if synthetic else nullcontext(None) as tmp:
        root = Path(tmp) if synthetic else ROOT/'data'
        if synthetic:
            cfg['duckdb']['temp_directory'] = str(root/'spill')
            generate(root,args.seed)
        with session(cfg) as db:
            run(args,root,path,cfg,db)
    if args.mode!='check-schema':
        print(path)


if __name__=='__main__':
    main()
