from contextlib import closing
from pathlib import Path
import json
import sqlite3
from dataclasses import replace
from functools import lru_cache
from hashlib import sha1
import duckdb
import logging
import math
import numpy as np
import pandas as pd

from src.actions import load_actions, traded, parity, width
from .config_loader import ROOT
from .data_loader import read, read_relation, resample, MINUTES
from .schema_adapter import Missing, OHLC
from .costs_and_lots import lot, size, charges, slip
from .strategies.base import Trade
from .strategies.ema5_bb import indicators

MIN = pd.Timedelta(minutes=1)


def regime(day):
    return 'bank_weeklies' if str(day)[:10] < '2024-11-20' else (
        'thursday' if str(day)[:10] < '2025-09-01' else 'tuesday')


class Market:
    def __init__(self, db, path, cfg, spot_only=False):
        self.db, self.path, self.cfg = db, path, cfg
        self.symbol = path.name
        self.actions = load_actions()
        self.demergers = sorted(ex for ex, event in self.actions.get(self.symbol, {}).items()
                                if event[0] == 'demerger')
        self.parity_cache = {}
        self.stock = self.symbol not in cfg['lots']
        self.spot = read(db,path/'spot_1m.parquet',cfg)
        if self.spot.empty:
            raise Missing('NO_SPOT')
        self.files = {}
        if not spot_only:
            for f in (path/'options').glob('expiry=*.parquet'):
                self.files[pd.Timestamp(f.stem.split('=')[1]).date()] = f
        self.calendar = np.busdaycalendar(holidays=cfg['holidays'])
        self.frames, self.features = {}, {}
        self.entry_quotes = lru_cache(64)(self._entry_quotes)
        self.snapshot = lru_cache(512)(self._snapshot)
        self.contract = lru_cache(16)(self._contract)
        self.chain = lru_cache(2)(self._chain)
        self.failures = {}
        root = path.parent.parent if self.stock else path.parent
        checkpoint = Path(cfg.get('checkpoint_db',root.parent/'state/checkpoint.sqlite'))
        if self.files and (root.resolve()==(ROOT/'data').resolve() or 'checkpoint_db' in cfg) and checkpoint.exists():
            underlying = json.loads((ROOT/'symbols.json').read_text())[self.symbol]['fyers']
            with closing(sqlite3.connect(checkpoint.resolve().as_uri()+'?mode=ro',uri=True)) as state:
                for expiry, status in state.execute(
                        "SELECT expiry_date, status FROM option_expiries WHERE underlying=?",
                        (underlying,)):
                    if status in ("complete", "parity_unavailable"):
                        continue
                    reason = "PARITY_FAILED_EXPIRY" if status == "parity_failed" else "INCOMPLETE_EXPIRY"
                    self.failures[pd.Timestamp(expiry).date()] = (
                        reason, f"{reason} {self.symbol} {expiry} {status}")
        self.incomplete_months = set()

    def bars(self,p):
        tf = p['timeframe']
        if tf not in self.frames:
            self.frames[tf] = resample(
                self.spot, tf, self.cfg.get('min_bar_coverage', .9) if tf in ('75m','1D') else 1
            )
        return self.frames[tf]

    def indicators(self,p):
        key = (p['timeframe'],p.get('bb_length',20),p.get('bb_std',1.5))
        if key not in self.features:
            bars = self.bars(p)
            if self.demergers:
                groups = np.searchsorted(self.demergers, bars.index.strftime('%Y-%m-%d'), side='right')
                self.features[key] = pd.concat([indicators(part,p) for _,part in bars.groupby(groups)])
            else:
                self.features[key] = indicators(bars,p)
        return self.features[key]

    def dte(self,t,expiry):
        return int(np.busday_count(t.date(),expiry,busdaycal=self.calendar))

    def monthly(self,e):
        month = str(e)[:7]
        override = {str(d) for d in self.cfg['monthly_expiries'].get(self.symbol, [])}
        if any(d.startswith(month) for d in override):
            return str(e) in override
        if self.stock:
            return True
        discovered = sorted(d for d in self.files if str(d).startswith(month))
        certified = month in self.cfg.get('complete_expiry_months',{}).get(self.symbol,[])
        if certified and discovered:
            return e == discovered[-1]
        # A directory listing alone cannot prove a trailing weekly isn't missing.
        if month not in self.incomplete_months:
            logging.warning('INCOMPLETE_EXPIRY_MONTH %s %s, supply monthly_expiries or complete_expiry_months',
                            self.symbol, month)
            self.incomplete_months.add(month)
        if self.symbol == 'BANKNIFTY' and str(e)>='2024-11-20':
            return True  # monthly-only market
        if discovered and e < discovered[-1]:
            return False
        return None

    def subset(self,e,field,value):
        frame,_ = self.chain(e)
        if isinstance(frame,pd.DataFrame):
            if field == 'timestamp':
                return frame.loc[value:value]
            return frame.loc[frame.strike==value]
        names = {name.lower():name for name in frame.columns}
        key = next((names[k.lower()] for k in [field,*self.cfg['aliases'][field]]
                    if k.lower() in names),None)
        if key is None:
            raise Missing('MISSING_COLUMN', field)
        column = duckdb.ColumnExpression(key)
        if field == 'timestamp':
            dtype = str(frame.types[frame.columns.index(key)])
            times = value if isinstance(value,tuple) else (value,)
            if dtype == 'TIMESTAMP WITH TIME ZONE':
                values = [t.to_pydatetime() for t in times]
            elif dtype in ('BIGINT','INTEGER','DOUBLE','UBIGINT'):
                unit = pd.Timedelta(1,unit=self.cfg['epoch_unit']).value
                values = [t.value // unit for t in times]
            else:
                raise Missing('INVALID_TIMEZONE',dtype)
            predicate = column.isin(*[duckdb.ConstantExpression(v) for v in values])
        else:
            predicate = column == duckdb.ConstantExpression(float(value))
        return read_relation(frame.filter(predicate),
                             self.files[e],self.cfg,True,filtered=True)

    def history(self,e,side,k):
        rows = self.subset(e,'strike',k)
        return rows.loc[rows.option_type==side]

    def _entry_quotes(self,e,prev,t):
        df = self.subset(e,'timestamp',(prev,t))
        lookup = df.reset_index().set_index(['timestamp','option_type','strike']).sort_index()
        return df,lookup

    def _snapshot(self,e,prev,side):
        quotes = self.subset(e,'timestamp',prev)
        return quotes[quotes.option_type==side]

    def clear(self):
        for cache in (self.contract,self.entry_quotes,self.snapshot,self.chain):
            cache.cache_clear()
        self.parity_cache.clear()
        self.features.clear()
        self.frames.clear()

    def _contract(self,e,side,k):
        history = self.history(e,side,k)
        rows = history[OHLC]
        # Validation masks bad prices. Retain nonpositive bars for the exit guard.
        rows = rows.loc[rows.notna().all(axis=1) | history.get('_nonpositive',False)]
        return {row.Index:row for row in rows.itertuples()}

    def _chain(self,e):
        if e in self.failures:
            raise Missing(*self.failures[e])
        try:
            path = self.files[e]
            relation = self.db.read_parquet(str(path), hive_partitioning=False)
            # Bound the eager path by both file size and decoded row count.
            if path.stat().st_size > 16*2**20 or relation.count('*').fetchall()[0][0] > 150000:
                return relation, None
            df = read_relation(relation,path,self.cfg,True)
        except Exception as err:
            self.failures[e] = (getattr(err,'code','SCHEMA_ERROR'),f'{e} {err}')
            raise Missing(*self.failures[e]) from err
        return df, df.reset_index().set_index(['timestamp','option_type','strike']).sort_index()

    def select(self,s,p,spot,result=None):
        mode, t = p.get('strike','atm'), s.entry
        for e in sorted(self.files):
            if e < t.date() or (p.get('monthly') and not self.monthly(e)):
                continue
            days = self.dte(t,e)
            if (self.symbol=='BANKNIFTY' and str(e)>='2024-11-20'
                    and not self.monthly(e)):
                continue
            if self.stock and days <= self.cfg['physical_guard']:
                continue
            if s.required_dte is not None and days != s.required_dte:
                continue
            if days < p.get('min_dte',0) or days > p.get('max_dte',9999):
                continue
            df, lookup = self.chain(e)
            prev = t-MIN
            if (t.hour,t.minute) == (9,15):
                # Opening gaps have no 09:14 quote. Require the preceding
                # observed session's final minute, never the entry candle.
                prior = self.spot.index.searchsorted(t)-1
                if prior >= 0:
                    prev = self.spot.index[prior].normalize()+929*MIN
            lazy = lookup is None
            if lazy:
                df,lookup = self.entry_quotes(e,prev,t)
            if t not in df.index:
                if prev in df.index:
                    raise Missing('MISSING_OPTION_BAR',f'{e} {t}')
                continue
            if prev not in df.index:
                raise Missing('MISSING_OPTION_BAR',str(prev),prev)
            key = (e,prev)
            if key not in self.parity_cache:
                ref = traded(self.actions,self.symbol,prev,e,self.spot.close.get(prev, np.nan))
                threshold = self.cfg['parity_threshold']['stock' if self.stock else 'index']
                self.parity_cache[key] = parity(df.loc[prev:prev],ref,threshold)
            reason = self.parity_cache[key]
            if reason == 'CORP_ACTION_MISMATCH':
                raise Missing(reason,f'{e} {prev}')
            if reason:
                if result is None:
                    logging.warning('%s %s %s',reason,e,prev)
                else:
                    result.log(prev,reason,str(e),'warning')
            spot = traded(self.actions,self.symbol,t,e,spot)
            if lazy:
                quotes = df.loc[prev:prev]
                quotes = quotes[quotes.option_type==s.side]
            else:
                quotes = self.snapshot(e,prev,s.side)
            if quotes.empty:
                raise Missing('MISSING_OPTION_BAR',str(prev),prev)
            if mode.startswith('delta'):
                valid = quotes.dropna(subset=['delta']) if 'delta' in quotes else quotes.iloc[:0]
                if valid.empty:
                    raise Missing('MISSING_GREEKS', str(prev))
                if len(valid) < len(quotes):
                    detail = f'{e} dropped={len(quotes)-len(valid)}'
                    if result is None:
                        logging.warning('PARTIAL_GREEKS_NA %s %s', t, detail)
                    else:
                        result.log(t, 'PARTIAL_GREEKS_NA', detail, 'warning')
            step = self.cfg['steps'].get(self.symbol)
            if not step:
                diffs = np.diff(sorted(quotes.strike.unique()))
                if not len(diffs):
                    raise Missing('UNKNOWN_STRIKE_STEP')
                step = min(diffs)
            atm = math.floor(spot/step+0.5)*step
            sign = 1 if s.side=='CE' else -1
            if mode.startswith('delta'):
                quotes = valid[(valid.strike-atm).abs() <= step*width(self.cfg,self.symbol)]
                if quotes.empty:
                    raise Missing('STRIKE_OUT_OF_RANGE',str(e))
                target = float(mode[5:])
                k = quotes.iloc[(quotes.delta.abs()-target).abs().argmin()].strike
            elif mode=='alert_boundary':
                boundary = s.alert['high' if sign==1 else 'low']
                boundary = traded(self.actions,self.symbol,s.trigger,e,boundary)
                k = sign*step*max(math.ceil(sign*boundary/step-1e-9),math.floor(sign*spot/step+1e-9)+1)
            else:
                k = atm + sign*step*(int(mode[5:]) if mode.startswith('steps') else 0)
            matches = quotes.strike[np.isclose(quotes.strike, k, atol=step*1e-8, rtol=0)]
            if abs(k-atm)>step*(width(self.cfg,self.symbol)+1e-8) or matches.empty:
                raise Missing('STRIKE_OUT_OF_RANGE',f'{e} {s.side} {k}')
            k = matches.iloc[0]
            key = (t,s.side,k)
            if key not in lookup.index:
                raise Missing('MISSING_OPTION_BAR',str(key))
            return e,days,k,lookup.loc[(prev,s.side,k)],lookup
        raise Missing('NO_ELIGIBLE_EXPIRY',str(p.get('min_dte',0)))


def execute(m,s,p,result,stage='options',trail_at=None):
    c,t,a = m.cfg,s.entry,s.alert
    if 'target_risk_inr' in p:
        c = c | {'target_risk_inr':p['target_risk_inr']}
    spot_only = stage=='spot'
    end = p.get('eod',c['eod'])
    if t.date()!=s.trigger.date():
        raise Missing('MISSING_SPOT_BAR')
    if p.get('intraday') and t.strftime('%H:%M') >= end:
        raise Missing('AFTER_CUTOFF')
    if t not in m.spot.index:
        raise Missing('MISSING_SPOT_BAR')
    entry = m.spot.at[t,'open']
    if pd.isna(entry):
        raise Missing('MISSING_SPOT_BAR')
    e = days = k = delta = iv = contract = lookup = None
    warnings = []
    if spot_only:
        raw = entry
    else:
        e,days,k,q,lookup = m.select(s,p,entry,result)
        delta,iv = (None if pd.isna(q.get(x)) else float(q[x]) for x in ('delta','iv'))
        contract = q.get('symbol')
        if pd.isna(contract):
            warnings.append('MISSING_CONTRACT_SYMBOL')
            result.log(t,warnings[-1],f'{e} {k} {s.side}','warning')
        raw = lookup.at[(t,s.side,k),'open']
        if pd.isna(raw) or raw <= 0:
            raise Missing('MISSING_OPTION_BAR')
        quotes = m.contract(e,s.side,k)
    # Stage 0 has no contract and uses a monthly proxy on its entry day.
    monthly = True if spot_only else m.monthly(e)
    try:
        units = lot(c,m.symbol,e or t.date(),is_monthly=monthly,trade_date=t)
    except ValueError as err:
        raise Missing('AMBIGUOUS_LOT_SIZE',str(err)) from err
    if not spot_only:
        # Opening snapshots can precede an overnight lot revision.
        vendor_lot = (lookup.at[(t,s.side,k),'lot_size'] if 'lot_size' in lookup
                      else q.get('lot_size'))
        if pd.notna(vendor_lot) and vendor_lot != units:
            raise Missing('LOT_SIZE_MISMATCH',f'{e} metadata={vendor_lot}, schedule={units}')
    if m.stock and m.symbol not in c['stock_lot_sizes']:
        warnings.append('LOT_SIZE_DEFAULTED')
        result.log(t,warnings[-1],'One unit per lot','warning')
    direction = 1 if s.side=='PE' else -1
    sign = direction if spot_only else -1
    costs = not spot_only or c['futures_view']
    friction = slip(c,raw) if costs else 0
    fill = raw + sign*friction
    if fill <= 0:
        raise Missing('NONPOSITIVE_FILL')
    premium_risk = None
    if not spot_only and s.stop is None:
        premium_risk = fill*(p.get('hard_sl',c['hard_sl'])-1)
    width = abs(entry-s.stop) if s.size_from_stop and s.stop is not None else a['high']-a['low']
    # Only delta-based risk crosses from adjusted spot into premium units.
    factor = 1.0 if spot_only else traded(m.actions,m.symbol,t,e,1.0)
    lots = size(c,units,width*factor,delta,premium_risk)
    if lots < 1:
        raise Missing('RISK_LIMIT')
    qty = lots*units
    stop = s.stop
    risk = abs(entry-stop) if stop is not None else None
    mode = p.get('exit','time_stop')
    limit = p.get('hold',6)*MINUTES[p['timeframe']] if (
        mode=='time_stop' or not p.get('intraday')) else None
    target = None
    if mode.startswith('r') and risk:
        target = entry + direction*risk*float(mode[1:])
    rolling = mode in ('ema5_touch','bb_mid_touch')
    if rolling:
        features = m.indicators(p)
        times = features.bar_close_ts.array
        levels = features['ema5' if mode=='ema5_touch' else 'mid'].array
        pos = times.searchsorted(t, side='right') - 1
    credit = fill*(1-float(mode[6:])) if mode.startswith('credit') else None
    hard = fill*p.get('hard_sl',c['hard_sl'])
    pending = None
    delay = 0
    previous = None
    decay = {}
    start = m.spot.index.get_loc(t)
    i = -1
    # A missing OHLC observation consumes trading time just like an absent row.
    # Bound pandas' timezone conversion while allowing long gaps to resume.
    chunk = (limit or 375) + c['grace'] + 2
    minutes = (row for offset in range(start, len(m.spot), chunk)
               for row in m.spot.iloc[offset:offset+chunk].itertuples())
    for b in minutes:
        now = b.Index
        if any(pd.isna(x) for x in (b.open,b.high,b.low,b.close)):
            if previous is None:
                raise Missing('MISSING_SPOT_BAR',str(now),now)
            continue
        i += 1
        if previous is not None and now != previous+MIN:
            if now.date() == previous.date():
                gap = (now-previous)//MIN - 1
            else:
                gap = (929-previous.hour*60-previous.minute + now.hour*60+now.minute-555)
                days_between = m.dte(previous,now.date())-1
                if c.get('holidays'):
                    gap += max(0,days_between)*MINUTES['1D']
                if days_between:
                    warnings.append('CALENDAR_GAP_WARNING')
                    result.log(now,warnings[-1],f'{previous} to {now}: extra weekdays={days_between}','warning')
                if p.get('intraday') or previous.date()==e:
                    raise Missing('missing_data_exit','No same-session exit',previous)
            if gap:
                warnings.append('SPOT_GAP_WARNING')
                detail = f'{previous} to {now}: missing_minutes={gap}'
                result.log(now,warnings[-1],detail,'warning')
                if gap > c.get('max_spot_gap_minutes',5):
                    raise Missing('MISSING_SPOT_BAR',detail,now)
                i += gap
        previous = now
        if rolling:
            while pos+1 < len(times) and times[pos+1] <= now:
                pos += 1
            target = levels[pos] if pos >= 0 else None
        clock = now.strftime('%H:%M')
        if e and now.date()>e:
            raise Missing('missing_data_exit',str(e),now)
        if not pending:
            if e and m.stock and m.dte(now,e)<=c['physical_guard']:
                pending = 'pre_expiry_exit'
            elif clock>=end and (p.get('intraday') or now.date()==e):
                pending = 'eod'
            elif limit and i>=limit:
                pending = 'time_stop'
        if (not pending and stop is not None and p.get('stop_mode')!='close'
                and direction*(b.open-stop)<=0):
            pending = 'spot_alert_sl'
        if not spot_only:
            key = (now,s.side,k)
            opt = quotes.get(now)
            if opt is not None and any(x <= 0 or not math.isfinite(x)
                                       for x in (opt.open,opt.high,opt.low,opt.close)):
                raise Missing('CORRUPT_ZERO_EXIT',str(key),now)
            if opt is None:
                if not pending and stop is not None:
                    extreme = b.low if direction==1 else b.high
                    if direction*((b.close if p.get('stop_mode')=='close' else extreme)-stop)<=0:
                        pending = 'spot_alert_sl'
                if pending and delay<c['grace']:
                    delay += 1
                    continue
                raise Missing('missing_data_exit' if pending else 'MISSING_OPTION_BAR',str(key),now)
            if i%60==0:
                decay[str(i//60)] = float(opt.open)
        out_spot = b.open
        out = b.open if spot_only else opt.open
        if pending:
            if delay:
                warnings.append('DELAYED_EXIT_BAR')
                result.log(now,warnings[-1],str(delay),'warning')
            break
        # Conservative OHLC tie convention: stop precedes intrabar profit.
        if trail_at is not None and now > trail_at:
            hard = min(hard,fill)
        adverse,favorable = (b.low,b.high) if direction==1 else (b.high,b.low)
        if not spot_only and opt.high>=hard:
            out = max(opt.open,hard)
            pending = 'option_hard_sl'
            break
        close_sl = p.get('stop_mode')=='close'
        test = b.close if close_sl else adverse
        if stop is not None and direction*(test-stop)<=0:
            pending = 'spot_alert_sl'
            if close_sl or (not spot_only and direction*(b.open-stop)>0):
                continue
            out_spot = b.open if direction*(b.open-stop)<=0 else stop
            if spot_only:
                out = out_spot
            break
        if target is not None and direction*(favorable-target)>=0:
            pending = mode
            if not spot_only and direction*(b.open-target)<0:
                continue
            out_spot = b.open if direction*(b.open-target)>=0 else target
            if spot_only:
                out = out_spot
            break
        if not spot_only and credit and opt.low<=credit:
            pending,out = 'credit_target',min(opt.open,credit)
            break
        if p.get('breakeven') and risk and direction*(favorable-entry)>=risk:
            stop = entry
    else:
        raise Missing('missing_data_exit','End of history',previous)
    if not spot_only and (out <= 0 or not math.isfinite(out)):
        raise Missing('CORRUPT_ZERO_EXIT',str(now),now)
    exit_slip = slip(c,out) if costs else 0
    exit_fill = out-sign*exit_slip
    pts = sign*(exit_fill-fill)
    gross = pts*qty
    sell,buy = (fill,exit_fill) if sign<0 else (exit_fill,fill)
    fees = charges(c,sell*qty,buy*qty,t if sign<0 else now,spot_only, buy_day=now if sign<0 else t)
    if not costs:
        fees = dict.fromkeys(fees,0.)
    net = gross-fees['total_charges_inr']
    # Directional R uses the underlying move. Premium R uses the configured
    # hard stop when explicitly selected, or when there is no spot stop.
    option_risk = None
    if not spot_only:
        option_risk = (fill*(p.get('hard_sl',c['hard_sl'])-1)
                       if 'hard_sl' in p or stop is None
                       else abs(delta or c["fallback_delta"])*risk*factor)
    ident = f'{result.strategy}/{result.config_id}/{m.symbol}/{stage}/{t}/{s.side}'
    return Trade(dict(trade_id=sha1(ident.encode()).hexdigest()[:20],strategy=result.strategy,
        config_id=result.config_id,symbol=m.symbol,direction=s.side,stage=stage,expiry_date=e,
        dte_at_entry=days,timeframe=p['timeframe'],alert_streak_len=s.streak,
        alert_bar_start_ist=a.get('bar_start_ts'),alert_bar_close_ist=a.get('bar_close_ts'),
        alert_high=a['high'],alert_low=a['low'],alert_ema5=a.get('ema5'),
        alert_bb_upper=a.get('upper'),alert_bb_lower=a.get('lower'),
        bb_length=p.get('bb_length',20),bb_std=p.get('bb_std',1.5),
        trigger_bar_ts_ist=s.trigger,entry_ts_ist=t,entry_spot=entry,entry_contract_symbol=contract,
        entry_strike=k,entry_option_type=None if spot_only else s.side,entry_delta=delta,
        entry_iv=iv,entry_option_price_raw=None if spot_only else raw,entry_slippage=friction,
        entry_fill_price=fill,exit_ts_ist=now,exit_spot=out_spot,
        exit_option_price_raw=None if spot_only else out,exit_slippage=exit_slip,
        exit_fill_price=exit_fill,exit_reason=pending,lot_size=units,num_lots=lots,
        gross_pnl_pts=pts,gross_pnl_inr=gross,net_pnl_inr=net,net_pnl_pts=net/qty,
        net_pct=100*net/(fill*qty),single_lot_inr=net/lots,
        breakeven=p.get('breakeven',False),stop_mode=p.get('stop_mode','touch'),initial_spot_stop=s.stop,spot_r_multiple=direction*(out_spot-entry)/risk if risk else None,
        option_r_multiple=pts/option_risk if option_risk else None,
        option_risk_basis=('hard_sl' if 'hard_sl' in p or s.stop is None else 'delta') if not spot_only else None,
        entry_regime=regime(t),bars_held=i/MINUTES[p['timeframe']],
        minutes_held=i,cost_regime=c['cost_regime'],expiry_regime=regime(e or t),
        data_warnings=','.join(warnings),hourly_premiums=str(decay),
        clearance_mode=p.get('clearance_mode','wick'),strike_mode=p.get('strike','atm'),
        trail_at=trail_at,hard_sl_multiple=p.get('hard_sl',c['hard_sl']),exit_mode=mode,**fees))


def simulate(m,source,p,result,stage='options'):
    for event in source(m,p,result):
        legs = event if isinstance(event,tuple) else (event,)
        if len(legs)>1 and m.cfg['sizing']=='risk_normalized':
            leg_params = p | {'target_risk_inr':m.cfg['target_risk_inr']/len(legs)}
        else:
            leg_params = p
        logs = [replace(result,skips=[],trades=[]) for _ in legs]
        try:
            trades = [execute(m,s,leg_params,log,stage).fields for s,log in zip(legs,logs)]
            if len(legs)==2 and p.get('trail_other'):
                first = min(range(2),key=lambda i:(
                    trades[i]['exit_ts_ist'], trades[i]['exit_reason']!='option_hard_sl'))
                if trades[first]['exit_reason']=='option_hard_sl':
                    j = 1-first
                    logs[j].skips.clear()
                    trades[j] = execute(m,legs[j],leg_params,logs[j],stage,trades[first]['exit_ts_ist']).fields
            result.trades.extend(trades)
            result.busy = max(r['exit_ts_ist'] for r in trades)
        except Missing as err:
            for log in logs:
                result.skips.extend(log.skips)
            result.log(err.ts or legs[0].entry,err.code,f'{stage} {err}')
        else:
            for log in logs:
                result.skips.extend(log.skips)
    return result
