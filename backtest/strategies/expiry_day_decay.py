from . import short_strangle


def signals(m,p,result):
    p['min_dte'] = p['max_dte'] = p['days']
    for pair in short_strangle.signals(m,p,result):
        t = pair[0].entry
        if any(m.dte(t,e)==p['days'] for e in m.files):
            yield pair
        elif not any(e>=t.date() for e in m.files):
            result.log(t,'NO_ELIGIBLE_EXPIRY')
