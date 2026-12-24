from dataclasses import replace
from . import short_strangle


def signals(m,p,result):
    for pair in short_strangle.signals(m,p,result):
        t = pair[0].entry
        if any(m.dte(t,e)==p['days'] for e in m.files):
            yield tuple(replace(s, required_dte=p['days']) for s in pair)
        elif not any(e>=t.date() for e in m.files):
            result.log(t,'NO_ELIGIBLE_EXPIRY')
