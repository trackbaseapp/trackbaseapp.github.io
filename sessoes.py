"""Horários das sessões (treinos, classificação, sprint, corrida) de cada etapa, das fontes oficiais.

Cada fonte devolve {data_da_corrida 'AAAA-MM-DD': [sessão, ...]} com a sessão no formato
  {'tipo': 'tl'|'treino'|'quali'|'hyperpole'|'sprintquali'|'sprint'|'warmup'|'corrida', 'n': 1, 'classe': 'Hypercar', 'hora': 'AAAA-MM-DDTHH:MM:SSZ'}
('n' e 'classe' só quando existem). A hora é sempre UTC; o app mostra no horário do aparelho.

Fontes (só leitura de páginas/feeds públicos, com intervalo de 6 h):
  F1 = Jolpica (api.jolpi.ca) · F2/F3 = fiaformula2.com / fiaformula3.com · WEC = fiawec.com
  MotoGP, Moto2 e Moto3 = api.motogp.pulselive.com · NASCAR Cup = cf.nascar.com
As categorias sem fonte automática ficam com o horário da corrida quando houver (ou nenhum).
"""
import json, re, time, urllib.request
from datetime import datetime, timedelta, timezone

UA = {'User-Agent': 'Mozilla/5.0 (compatible; TrackBase/1.0; +https://trackbaseapp.com)'}


def _get(url, tentativas=3):
    for i in range(tentativas):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return r.read().decode('utf-8', 'replace')
        except Exception:
            if i == tentativas - 1:
                raise
            time.sleep(3 * (i + 1))


def _utc(local_iso, offset=None):
    """'2026-05-07T11:00:00' + '+02:00' (ou já com fuso) → '2026-05-07T09:00:00Z'."""
    s = local_iso.strip()
    if offset and not re.search(r'([+-]\d{2}:?\d{2}|Z)$', s):
        s += offset
    s = s.replace('Z', '+00:00')
    s = re.sub(r'([+-]\d{2})(\d{2})$', r'\1:\2', s)
    d = datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _add(out, data_corrida, sess):
    out.setdefault(data_corrida, []).append(sess)


def _ordena(out):
    for k in out:
        out[k].sort(key=lambda s: s['hora'])
        # numera sessões repetidas sem número (ex.: duas classificações em Mônaco)
        cont = {}
        for s in out[k]:
            if 'n' not in s and 'classe' not in s:
                cont.setdefault(s['tipo'], []).append(s)
        for lst in cont.values():
            if len(lst) > 1 and lst[0]['tipo'] != 'corrida':
                for i, s in enumerate(lst): s['n'] = i + 1
    return out


# ------------------------------------------------------------------ F1 (Jolpica)
F1_TIPOS = {'FirstPractice': ('tl', 1), 'SecondPractice': ('tl', 2), 'ThirdPractice': ('tl', 3),
            'SprintQualifying': ('sprintquali', None), 'SprintShootout': ('sprintquali', None),
            'Sprint': ('sprint', None), 'Qualifying': ('quali', None)}


def f1(ano):
    d = json.loads(_get(f'https://api.jolpi.ca/ergast/f1/{ano}.json?limit=100'))
    out = {}
    for r in d['MRData']['RaceTable']['Races']:
        if not r.get('time'):
            continue
        dia = r['date']
        for k, (tipo, n) in F1_TIPOS.items():
            x = r.get(k)
            if x and x.get('time'):
                s = {'tipo': tipo, 'hora': _utc(f"{x['date']}T{x['time']}")}
                if n: s['n'] = n
                _add(out, dia, s)
        _add(out, dia, {'tipo': 'corrida', 'hora': _utc(f"{r['date']}T{r['time']}")})
    return _ordena(out)


# ------------------------------------------------------------------ F2 / F3 (site oficial, calendário embutido na página)
def _f2f3(site):
    # a página inicial traz o calendário da temporada com as sessões ("meetingSessions", com fuso de cada etapa)
    h = _get(f'https://www.{site}/').replace('\\"', '"')
    out = {}
    for m in re.finditer(r'"meetingSessions":(\[.*?\])', h):
        try:
            ss = json.loads(m.group(1))
        except Exception:
            continue
        corridas = [s for s in ss if s.get('sessionType') == 'Race' and s.get('startTime')]
        if not corridas:
            continue
        ult = max(corridas, key=lambda s: s['startTime'])
        dia = ult['startTime'][:10]
        if dia in out:
            continue
        for s in ss:
            if not s.get('startTime'):
                continue
            hora = _utc(s['startTime'], s.get('gmtOffset'))
            t = s.get('sessionType')
            if t == 'Practice': x = {'tipo': 'tl'}
            elif t == 'Qualifying': x = {'tipo': 'quali'}
            elif t == 'Race': x = {'tipo': 'corrida' if s is ult else 'sprint'}
            else: continue
            x['hora'] = hora
            _add(out, dia, x)
    return _ordena(out)


def f2(ano):
    return {k: v for k, v in _f2f3('fiaformula2.com').items() if k.startswith(str(ano))}


def f3(ano):
    return {k: v for k, v in _f2f3('fiaformula3.com').items() if k.startswith(str(ano))}


# ------------------------------------------------------------------ WEC (site oficial: dados estruturados de cada prova)
WEC = 'https://www.fiawec.com'


def wec(ano):
    slugs = set()
    for pg in ['/en', f'/en/season/{ano}']:
        try:
            slugs |= set(re.findall(r'href="(/en/race/[a-z0-9-]+-%d)"' % ano, _get(WEC + pg)))
        except Exception:
            pass
    out = {}
    for sl in sorted(slugs):
        try:
            h = _get(WEC + sl)
        except Exception:
            continue
        ss = []
        for m in re.finditer(r'"name":\s*"([^"]+)",\s*"startDate":\s*"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}[^"]*)"', h):
            nome, ini = m.group(1), m.group(2)
            if ini[11:16] == '00:00':
                continue  # dia sem horário divulgado
            nl = nome.lower()
            classe = 'Hypercar' if 'hypercar' in nl else 'LMGT3' if 'lmgt3' in nl else None
            n = re.search(r'free practice (\d)', nl)
            if n: x = {'tipo': 'tl', 'n': int(n.group(1))}
            elif nl.startswith('hyperpole'): x = {'tipo': 'hyperpole'}
            elif nl.startswith('qualifying'): x = {'tipo': 'quali'}
            elif nl.startswith('warm'): x = {'tipo': 'warmup'}
            elif nl.startswith('race'): x = {'tipo': 'corrida'}
            else: continue
            if classe: x['classe'] = classe
            x['hora'] = _utc(ini)
            ss.append(x)
        corrida = [s for s in ss if s['tipo'] == 'corrida']
        if corrida:
            # o dia da etapa no calendário é o da chegada; nas corridas longas a largada pode ser na véspera
            dia = corrida[0]['hora'][:10]
            for s in ss:
                _add(out, dia, s)
        time.sleep(1)
    return _ordena(out)


# ------------------------------------------------------------------ MotoGP (API pública do site oficial)
def motogp(ano, sigla='MGP'):
    d = json.loads(_get(f'https://api.motogp.pulselive.com/motogp/v1/events?seasonYear={ano}'))
    out = {}
    for ev in d:
        if ev.get('kind') != 'GP':
            continue
        ss = []
        for b in ev.get('broadcasts') or []:
            cat = (b.get('category') or {}).get('acronym') if isinstance(b.get('category'), dict) else b.get('category')
            if cat != sigla or b.get('type') != 'SESSION' or not b.get('date_start'):
                continue
            # pela sigla oficial: FP1/FP2/FP3, PR (treino que vale vaga no Q2), SPQ, Q1/Q2, SPR, WUP, RAC
            sg = (b.get('shortname') or '').upper()
            m = re.fullmatch(r'(FP|Q)(\d)', sg)
            if m: x = {'tipo': 'tl' if m.group(1) == 'FP' else 'quali', 'n': int(m.group(2))}
            elif sg == 'PR': x = {'tipo': 'treino'}
            elif sg == 'SPQ': x = {'tipo': 'sprintquali'}
            elif sg == 'SPR': x = {'tipo': 'sprint'}
            elif sg == 'WUP': x = {'tipo': 'warmup'}
            elif sg == 'RAC': x = {'tipo': 'corrida'}
            else: continue
            x['hora'] = _utc(b['date_start'])
            ss.append(x)
        corrida = [s for s in ss if s['tipo'] == 'corrida']
        if corrida:
            dia = ev['date_end'][:10] if ev.get('date_end') else corrida[0]['hora'][:10]
            for s in ss:
                _add(out, dia, s)
    return _ordena(out)


# ------------------------------------------------------------------ NASCAR Cup (feed público do site oficial)
def nascar(ano):
    from zoneinfo import ZoneInfo
    d = json.loads(_get(f'https://cf.nascar.com/cacher/{ano}/race_list_basic.json'))
    out = {}
    for r in d.get('series_1', []):
        ss = []
        for x in r.get('schedule') or []:
            rt, h = x.get('run_type'), x.get('start_time_utc')
            if not h or rt not in (1, 2):
                continue
            ss.append({'tipo': {1: 'tl', 2: 'quali'}[rt], 'hora': _utc(h)})
        # largada: "race_date" vem no horário da costa leste dos EUA (o item "Race" da programação às vezes é a cerimônia)
        if not r.get('race_date'):
            continue
        ld = datetime.fromisoformat(r['race_date']).replace(tzinfo=ZoneInfo('America/New_York'))
        if ld.hour == 0 and ld.minute == 0:
            continue  # sem horário divulgado
        ss.append({'tipo': 'corrida', 'hora': ld.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')})
        tls = [s for s in ss if s['tipo'] == 'tl']
        if len(tls) > 1:
            for i, s in enumerate(sorted(tls, key=lambda s: s['hora'])): s['n'] = i + 1
        dia = r['race_date'][:10]
        for s in ss:
            _add(out, dia, s)
    return _ordena(out)


FONTES = {'f1': f1, 'f2': f2, 'f3': f3, 'wec': wec, 'motogp': motogp, 'nascar': nascar,
          'moto2': lambda ano: motogp(ano, 'MT2'), 'moto3': lambda ano: motogp(ano, 'MT3')}


def aplicar(cal, est, log=print, forcar=False):
    """Põe 'sessoes' (e 'hora' da corrida, se faltar) nas etapas do calendário. Consulta as fontes no máximo
    a cada 6 h; entre uma consulta e outra usa o que ficou guardado no estado."""
    guard = est.setdefault('sessoes', {})
    consultar = forcar or time.time() - est.get('sessoes_ts', 0) > 6 * 3600
    for chave, bloco in cal.items():
        if not isinstance(bloco, dict) or '_' not in chave:
            continue
        pre, ano = chave.rsplit('_', 1)
        if pre not in FONTES or not ano.isdigit():
            continue
        if consultar:
            try:
                guard[chave] = FONTES[pre](int(ano))
                log('sessões', chave, len(guard[chave]), 'etapas com horário')
            except Exception as e:
                log('sessões', chave, 'falhou:', e)
        fonte = guard.get(chave) or {}
        for e in bloco.get('etapas', []):
            d = e.get('data')
            if not d:
                continue
            # a data da fonte pode ser a do dia da corrida ou a véspera/dia seguinte (fuso, corrida longa)
            ss = None
            for k in (0, -1, 1):
                dia = (datetime.fromisoformat(d) + timedelta(days=k)).strftime('%Y-%m-%d')
                if dia in fonte:
                    ss = fonte[dia]; break
            if not ss:
                continue
            e['sessoes'] = ss
            corrida = [s for s in ss if s['tipo'] == 'corrida']
            if corrida and not e.get('hora'):
                e['hora'] = corrida[0]['hora']
    if consultar:
        est['sessoes_ts'] = time.time()
