#!/usr/bin/env python3
"""Atualizador de dados do TrackBase.

Junta calendário (app/src/data/calendarios.json), resultados e classificações e grava:
  servidor/publico/dados.json   -> o que o app baixa
  app/src/data/dados-base.json  -> cópia que vai dentro do app (funciona sem internet desde o 1º uso)

Fontes: F1 = Jolpica (api.jolpi.ca, sucessora do Ergast); WEC = Wikipédia (CC BY-SA, citar).
Cadência (roda a cada 5 min pelo launchd; o próprio script decide se trabalha):
  - fim de semana de corrida (sexta a segunda de qualquer etapa F1/WEC): toda vez (5 min);
  - fora disso: a cada 6 horas.
Use --forcar para rodar já.
"""
import glob, hashlib, html, json, os, re, sys, time, urllib.error, urllib.request
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

RAIZ = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(os.path.dirname(RAIZ), 'app')
# No servidor (GitHub Actions) os caminhos vêm por variável de ambiente; no Mac valem os padrões.
CAL = os.environ.get('TRACKBASE_CAL') or os.path.join(APP, 'src/data/calendarios.json')
SAIDA = os.environ.get('TRACKBASE_SAIDA') or os.path.join(RAIZ, 'publico/dados.json')
BASE_APP = os.path.join(APP, 'src/data/dados-base.json') if os.path.isdir(APP) else None
ESTADO = os.environ.get('TRACKBASE_ESTADO') or os.path.join(RAIZ, 'estado.json')
LINK_APP = 'https://apps.apple.com/br/app/trackbase-racing-data/id6848877196'
UA = {'User-Agent': 'TrackBaseDataBot/0.1 (app de dados de corrida)'}


def log(*a):
    print(datetime.now().strftime('%d/%m %H:%M:%S'), *a, flush=True)


def get_json(url, tentativas=3):
    for i in range(tentativas):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:  # 429 = pediu rápido demais: espera e tenta de novo
            if i == tentativas - 1:
                raise
            time.sleep(int(e.headers.get('Retry-After') or 0) or (20 if e.code == 429 else 3) * (i + 1))
        except Exception:  # rede instável: tenta de novo
            if i == tentativas - 1:
                raise
            time.sleep(2 + 3 * i)


# ---------------------------------------------------------------- F1 (Jolpica)
J = 'https://api.jolpi.ca/ergast/f1'


def jolpica(path):
    time.sleep(0.4)  # limite da API: 4 req/s
    return get_json(f'{J}/{path}')['MRData']


SESSOES = {'FirstPractice': 'TL1', 'SecondPractice': 'TL2', 'ThirdPractice': 'TL3', 'SprintQualifying': 'Classificação sprint',
           'Sprint': 'Sprint', 'Qualifying': 'Classificação'}


def f1_horarios(ano):
    """horário (UTC) da corrida e das sessões, quando a F1 já publicou."""
    out = {}
    for race in jolpica(f'{ano}.json?limit=100')['RaceTable']['Races']:
        if not race.get('time'):
            continue
        h = {'corrida': f"{race['date']}T{race['time']}"}
        h['sessoes'] = [{'nome': n, 'hora': f"{race[k]['date']}T{race[k]['time']}"} for k, n in SESSOES.items() if race.get(k, {}).get('time')]
        out[int(race['round'])] = h
    return out


def f1_temporada(ano):
    out = {'resultados': {}, 'pilotos': [], 'construtores': [], 'rodada': 0}
    try:
        out['horarios'] = f1_horarios(ano)
    except Exception as e:
        log('horários F1', ano, e); out['horarios'] = {}
    for pos in (1, 2, 3):
        for race in jolpica(f'{ano}/results/{pos}/?limit=100')['RaceTable']['Races']:
            r = out['resultados'].setdefault(int(race['round']), {'podio': [None, None, None]})
            x = race['Results'][0]
            r['podio'][pos - 1] = {'nome': f"{x['Driver']['givenName']} {x['Driver']['familyName']}", 'equipe': x['Constructor']['name']}
    for race in jolpica(f'{ano}/sprint/1/?limit=100')['RaceTable']['Races']:
        x = race['SprintResults'][0]
        out['resultados'].setdefault(int(race['round']), {'podio': [None, None, None]})['sprint'] = f"{x['Driver']['givenName']} {x['Driver']['familyName']}"
    ds = jolpica(f'{ano}/driverstandings/?limit=100')['StandingsTable']['StandingsLists']
    if ds:
        out['rodada'] = int(ds[0]['round'])
        out['pilotos'] = [{'pos': int(s['position']) if s.get('position') else i + 1, 'nome': f"{s['Driver']['givenName']} {s['Driver']['familyName']}",
                           'equipe': s['Constructors'][-1]['name'] if s['Constructors'] else '', 'pontos': float(s['points']), 'vitorias': int(s['wins'])}
                          for i, s in enumerate(ds[0]['DriverStandings'])]
    cs = jolpica(f'{ano}/constructorstandings/?limit=100')['StandingsTable']['StandingsLists']
    if cs:
        out['construtores'] = [{'pos': int(s['position']) if s.get('position') else i + 1, 'nome': s['Constructor']['name'],
                                'pontos': float(s['points']), 'vitorias': int(s['wins'])} for i, s in enumerate(cs[0]['ConstructorStandings'])]
    return out


# ---------------------------------------------------------------- Wikipédia
W = 'https://en.wikipedia.org/w/api.php?format=json&action=parse&page='


_paginas = {}


def wiki_secao(pagina, titulos):
    """baixa a página inteira uma vez por execução e separa as seções pelos títulos."""
    if pagina not in _paginas:
        try:
            time.sleep(1.0)
            _paginas[pagina] = get_json(W + pagina + '&prop=text&redirects=1')['parse']['text']['*']
        except Exception as e:
            log('Wikipédia', pagina, e); _paginas[pagina] = ''
    h = _paginas[pagina]
    partes = re.split(r'<h[2-5][^>]*>(.*?)</h[2-5]>', h, flags=re.S)
    out = {}
    for i in range(1, len(partes) - 1, 2):
        t = texto(partes[i])
        if t in titulos and t not in out:
            out[t] = partes[i + 1]
    return out


def texto(c):
    c = re.sub(r'<sup[^>]*>.*?</sup>', '', c, flags=re.S)
    c = re.sub(r'<br ?/?>', ' / ', c)
    c = re.sub(r'<style.*?</style>', '', c, flags=re.S)
    return re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', '', c))).strip()


def tabelas(h):
    """devolve cada <table> como grade (rowspan/colspan expandidos)."""
    out = []
    for t in re.findall(r'<table[^>]*>(.*?)</table>', h, re.S):
        grade, pend = [], {}
        for tr in re.findall(r'<tr[^>]*>(.*?)</tr>', t, re.S):
            linha, col = [], 0
            cels = re.findall(r'<t([hd])([^>]*)>(.*?)</t[hd]>', tr, re.S)
            ci = 0
            while ci < len(cels) or col in pend:
                if col in pend:
                    v, n = pend[col]
                    linha.append(v)
                    if n > 1: pend[col] = (v, n - 1)
                    else: del pend[col]
                    col += 1
                    continue
                tipo, attr, c = cels[ci]; ci += 1
                v = texto(c)
                rs = int(m.group(1)) if (m := re.search(r'rowspan="(\d+)"', attr)) else 1
                cs = int(m.group(1)) if (m := re.search(r'colspan="(\d+)"', attr)) else 1
                for k in range(cs):
                    linha.append(v)
                    if rs > 1: pend[col] = (v, rs - 1)
                    col += 1
            grade.append(linha)
        out.append(grade)
    return out


def num(s):
    m = re.match(r'^\s*(\d+(?:\.\d+)?)', s or '')
    return float(m.group(1)) if m else None


def classificacao(h, nome_col='Driver'):
    for g in tabelas(h):
        cab = next((l for l in g if 'Points' in l), None)
        if not cab:
            continue
        ip = cab.index('Points')
        iname = next((i for i, x in enumerate(cab) if x in (nome_col, 'Driver', 'Manufacturer', 'Team', 'Car')), 1)
        iteam = cab.index('Team') if 'Team' in cab and cab.index('Team') != iname else None
        icar = cab.index('Car') if 'Car' in cab else None
        res = []
        for l in g[g.index(cab) + 1:]:
            if len(l) <= ip or num(l[0]) is None or num(l[ip]) is None:
                continue
            item = {'pos': int(num(l[0])), 'nome': l[iname] if nome_col != 'Team' else l[iteam if iteam is not None else iname], 'pontos': num(l[ip])}
            if nome_col == 'Team' and icar is not None: item['carro'] = l[icar]
            if iteam is not None and nome_col != 'Team': item['equipe'] = l[iteam]
            res.append(item)
        if res:
            # fabricantes aparecem uma vez por carro: fica só a 1ª linha de cada nome
            vistos, uni = set(), []
            for x in res:
                k = (x['nome'], x.get('equipe'))
                if nome_col == 'Manufacturer' and k in vistos: continue
                vistos.add(k); uni.append(x)
            return uni
    return []


def wec_temporada(ano):
    pag = f'{ano}_FIA_World_Endurance_Championship'
    S = wiki_secao(pag, ['Race results', "Hypercar World Endurance Drivers' Championship", 'FIA Endurance Trophy for LMGT3 Drivers',
                         "Hypercar World Endurance Manufacturers' Championship", 'FIA Endurance Trophy for LMGT3 Teams', 'Hypercar', 'LMGT3'])
    out = {'resultados': {}, 'hypercar_pilotos': [], 'hypercar_fabricantes': [], 'lmgt3_pilotos': [], 'lmgt3_equipes': [], 'inscritos': {}}
    if 'Race results' in S:
        for g in tabelas(S['Race results']):
            cab = g[0] if g else []
            if 'Hypercar winners' not in cab:
                continue
            ih, ig = cab.index('Hypercar winners'), cab.index('LMGT3 winners')
            linhas = [l for l in g[1:] if len(l) > ig and num(l[0]) is not None]
            for a, b in zip(linhas[0::2], linhas[1::2]):
                rnd = int(num(a[0]))
                out['resultados'][rnd] = {'hypercar': {'carro': a[ih], 'pilotos': b[ih]}, 'lmgt3': {'carro': a[ig], 'pilotos': b[ig]}}
    out['hypercar_pilotos'] = classificacao(S.get("Hypercar World Endurance Drivers' Championship", ''))
    out['lmgt3_pilotos'] = classificacao(S.get('FIA Endurance Trophy for LMGT3 Drivers', ''))
    out['hypercar_fabricantes'] = classificacao(S.get("Hypercar World Endurance Manufacturers' Championship", ''), 'Manufacturer')
    out['lmgt3_equipes'] = classificacao(S.get('FIA Endurance Trophy for LMGT3 Teams', ''), 'Team')
    # inscritos (para a temporada ainda zerada)
    for classe in ('Hypercar', 'LMGT3'):
        if classe not in S:
            continue
        pilotos, equipes = [], []
        for g in tabelas(S[classe]):
            cab = g[0] if g else []
            if 'Drivers' not in cab:
                continue
            ie, idr, ic = cab.index('Entrant'), cab.index('Drivers'), cab.index('Car')
            for l in g[1:]:
                if len(l) <= idr: continue
                e = re.sub(r'\[.*?\]', '', l[ie]).strip(); d = re.sub(r'\[.*?\]', '', l[idr]).strip()
                if d and d not in ('TBA', 'TBC') and d not in [p['nome'] for p in pilotos]:
                    pilotos.append({'nome': d, 'equipe': e})
                if e and e not in [x['nome'] for x in equipes]:
                    equipes.append({'nome': e, 'carro': l[ic]})
        out['inscritos'][classe] = {'pilotos': pilotos, 'equipes': equipes}
    return out


# ---------------------------------------------------------------- MotoGP (Wikipédia)
def _tabela_pts(h, nome):
    """classificação da MotoGP: cabeçalho 'Pos.' ... 'Pts'; conta vitórias (1º nas colunas de corrida)."""
    for g in tabelas(h):
        cab = next((l for l in g if l and l[0] in ('Pos.', 'Pos') and l[-1] == 'Pts'), None)
        if not cab: continue
        ini = next(i for i, x in enumerate(cab) if x.endswith('/'))
        res, vistos = [], set()
        for l in g[g.index(cab) + 1:]:
            if len(l) != len(cab) or num(l[0]) is None or num(l[-1]) is None: continue
            item = {'pos': int(num(l[0])), 'nome': l[cab.index(nome)], 'pontos': num(l[-1])}
            if 'Team' in cab and nome != 'Team': item['equipe'] = l[cab.index('Team')]
            if 'Bike' in cab: item['moto'] = l[cab.index('Bike')]
            v = sum(1 for x in l[ini:-1] if x.strip() == '1')
            if v and nome == 'Rider': item['vitorias'] = v
            if item['nome'] in vistos: continue
            vistos.add(item['nome']); res.append(item)
        return res
    return []


def motogp_temporada(ano):
    pag = f'{ano}_MotoGP_World_Championship'
    S = wiki_secao(pag, ['Grands Prix', "Riders' standings", "Constructors' standings", "Teams' standings", 'Teams and riders'])
    out = {'resultados': {}, 'pilotos': [], 'construtores': [], 'equipes': [], 'inscritos': {'pilotos': [], 'equipes': []}}
    for g in tabelas(S.get('Grands Prix', '')):
        cab = g[0] if g else []
        if 'Winning rider' not in cab: continue
        for l in g[1:]:
            if len(l) < len(cab) or num(l[0]) is None: continue
            w = l[cab.index('Winning rider')]
            if not w or w.lower().startswith(('cancel', 'race cancel')): continue
            out['resultados'][int(num(l[0]))] = {'vencedor': w, 'equipe': l[cab.index('Winning team')],
                                                 'construtor': l[cab.index('Winning constructor')], 'pole': l[cab.index('Pole position')]}
    out['pilotos'] = _tabela_pts(S.get("Riders' standings", ''), 'Rider')
    out['construtores'] = _tabela_pts(S.get("Constructors' standings", ''), 'Constructor')
    out['equipes'] = _tabela_pts(S.get("Teams' standings", ''), 'Team')
    for g in tabelas(S.get('Teams and riders', '')):
        cab = g[0] if g else []
        if 'Rider' not in cab or 'Rounds' not in cab: continue
        for l in g[1:]:
            if len(l) < len(cab): continue
            r, t = re.sub(r'\[.*?\]', '', l[cab.index('Rider')]).strip(), l[cab.index('Team')]
            if l[cab.index('Rounds')] not in ('All', 'TBA', '') and not ano > 2026: continue  # só titulares
            if r and r not in ('TBA', 'TBC') and r not in [p['nome'] for p in out['inscritos']['pilotos']]:
                out['inscritos']['pilotos'].append({'nome': r, 'equipe': t, 'carro': l[cab.index('Constructor')]})
            if t and t not in [x['nome'] for x in out['inscritos']['equipes']]:
                out['inscritos']['equipes'].append({'nome': t, 'carro': l[cab.index('Constructor')]})
    return out


def moto23_temporada(cat, ano):
    """Moto2 / Moto3 (Wikipédia, mesmas tabelas da MotoGP; os títulos das seções levam 'Championship')."""
    pag = f'{ano}_{cat}_World_Championship'
    S = wiki_secao(pag, ['Grands Prix', "Riders' Championship standings", "Constructors' Championship standings",
                         "Teams' Championship standings", 'Teams and riders'])
    out = {'resultados': {}, 'pilotos': [], 'construtores': [], 'equipes': [], 'inscritos': {'pilotos': [], 'equipes': []}}
    for g in tabelas(S.get('Grands Prix', '')):
        cab = g[0] if g else []
        if 'Winning rider' not in cab: continue
        for l in g[1:]:
            if len(l) < len(cab) or num(l[0]) is None: continue
            w = l[cab.index('Winning rider')]
            if not w or w.lower().startswith(('cancel', 'race cancel')): continue
            out['resultados'][int(num(l[0]))] = {'vencedor': w, 'equipe': l[cab.index('Winning team')],
                                                 'construtor': l[cab.index('Winning constructor')], 'pole': l[cab.index('Pole position')]}
    out['pilotos'] = _tabela_pts(S.get("Riders' Championship standings", ''), 'Rider')
    out['construtores'] = _tabela_pts(S.get("Constructors' Championship standings", ''), 'Constructor')
    out['equipes'] = _tabela_pts(S.get("Teams' Championship standings", ''), 'Team')
    for g in tabelas(S.get('Teams and riders', '')):
        cab = g[0] if g else []
        if 'Rider' not in cab or 'Team' not in cab: continue  # antes da temporada a tabela vem sem 'Rounds'
        for l in g[1:]:
            if len(l) < len(cab): continue
            r, t = re.sub(r'\[.*?\]', '', l[cab.index('Rider')]).strip(), l[cab.index('Team')]
            if 'Rounds' in cab and l[cab.index('Rounds')] not in ('All', 'TBA', '') and not ano > 2026: continue
            if r and r not in ('TBA', 'TBC', 'TBD') and not r.lower().startswith('source') and r not in [p['nome'] for p in out['inscritos']['pilotos']]:
                out['inscritos']['pilotos'].append({'nome': r, 'equipe': t, 'carro': l[cab.index('Constructor')], 'numero': (l[cab.index('No.')] if 'No.' in cab else '').replace('TBA', '')})
            if t and t not in [x['nome'] for x in out['inscritos']['equipes']]:
                out['inscritos']['equipes'].append({'nome': t, 'carro': l[cab.index('Constructor')]})
    return out


# ---------------------------------------------------------------- WRC (Wikipédia)
def wrc_temporada(ano):
    """Mundial de Rali: vencedores (piloto + navegador), classificação de pilotos, navegadores e fabricantes; inscritos antes da temporada."""
    pag = f'{ano}_World_Rally_Championship'
    S = wiki_secao(pag, ['Season summary', 'FIA World Rally Championship for Drivers', 'FIA World Rally Championship for Co-Drivers',
                         'FIA World Rally Championship for Manufacturers', 'Entrants'])
    out = {'resultados': {}, 'pilotos': [], 'navegadores': [], 'construtores': [], 'inscritos': {'pilotos': [], 'equipes': []}}
    for g in tabelas(S.get('Season summary', '')):
        cab = g[0] if g else []
        if 'Winning driver' not in cab: continue
        for l in g[1:]:
            if len(l) < len(cab) or num(l[0]) is None: continue
            w = l[cab.index('Winning driver')]
            if not w or w.lower().startswith(('rally removed', 'cancel')): continue
            out['resultados'][int(num(l[0]))] = {'vencedor': w, 'navegador': l[cab.index('Winning co-driver')],
                                                 'equipe': l[cab.index('Winning entrant')]}
    vit = {}
    for r in out['resultados'].values(): vit[r['vencedor']] = vit.get(r['vencedor'], 0) + 1
    vitn = {}
    for r in out['resultados'].values(): vitn[r['navegador']] = vitn.get(r['navegador'], 0) + 1
    def pts(h, col, v=None):
        for g in tabelas(h):
            cab = next((l for l in g if l and l[0] in ('Pos.', 'Pos') and l[-1] in ('Points', 'Pts')), None)
            if not cab: continue
            res, vistos = [], set()
            for l in g[g.index(cab) + 1:]:
                if len(l) != len(cab) or num(l[0]) is None or num(l[-1]) is None: continue
                n = l[cab.index(col)]
                if n in vistos: continue
                vistos.add(n); item = {'pos': int(num(l[0])), 'nome': n, 'pontos': num(l[-1])}
                if v and v.get(n): item['vitorias'] = v[n]
                res.append(item)
            return res
        return []
    out['pilotos'] = pts(S.get('FIA World Rally Championship for Drivers', ''), 'Driver', vit)
    out['navegadores'] = pts(S.get('FIA World Rally Championship for Co-Drivers', ''), 'Co-driver', vitn)
    out['construtores'] = pts(S.get('FIA World Rally Championship for Manufacturers', ''), 'Manufacturer')
    # equipe e carro de cada piloto (inscritos da 1ª tabela, a das equipes de fábrica)
    ent = {}
    for g in tabelas(S.get('Entrants', '')):
        cab = g[0] if g else []
        if 'Driver name' not in cab: continue
        for l in g[1:]:
            if len(l) < len(cab) or not l[cab.index('Driver name')] or l[0] == 'Sources:': continue
            d = l[cab.index('Driver name')]
            if d in ('TBA', 'TBC', 'TBD') or d in ent: continue
            ent[d] = {'nome': d, 'navegador': l[cab.index('Co-driver name')], 'equipe': l[cab.index('Entrant')], 'carro': l[cab.index('Car')],
                      'numero': (l[cab.index('No.')] if 'No.' in cab else '').replace('TBA', '')}
    for p_ in out['pilotos']:
        e = ent.get(p_['nome'])
        if e: p_['equipe'] = e['equipe']; p_['carro'] = e['carro']; p_['navegador'] = e['navegador']
    out['inscritos']['pilotos'] = list(ent.values())
    vist = set()
    for e in ent.values():
        if e['equipe'] not in vist: vist.add(e['equipe']); out['inscritos']['equipes'].append({'nome': e['equipe'], 'carro': e['carro']})
    return out


# ---------------------------------------------------------------- Stock Car Pro Series (Wikipédia)
def stock_temporada(ano):
    pag = f'{ano}_Stock_Car_Pro_Series'
    S = wiki_secao(pag, ['Season summary', "Drivers' Championship", "Teams' Championship", 'Teams and drivers'])
    out = {'resultados': {}, 'pilotos': [], 'equipes': [], 'inscritos': {'pilotos': [], 'equipes': []}}
    for g in tabelas(S.get('Season summary', '')):
        cab = next((l for l in g if 'Winning team' in l), None)
        if not cab: continue
        for l in g[g.index(cab) + 1:]:
            if len(l) != len(cab) or num(l[0]) is None: continue
            w, t = l[cab.index('Winning team') - 1], l[cab.index('Winning team')]
            if not w or w.lower().startswith('cancel'): continue
            corrida = l[1] if l[1] != l[0] else 'E'
            pole = l[cab.index('Pole position')]
            out['resultados'].setdefault(int(num(l[0])), {'corridas': []})['corridas'].append(
                {'corrida': corrida, 'vencedor': w.replace('\n', ' e '), 'equipe': t, 'pole': pole})
    for g in tabelas(S.get("Drivers' Championship", '')):
        cab = next((l for l in g if l and l[0] == 'Pos' and l[-1] == 'Pts'), None)
        if not cab: continue
        vistos = set()
        for l in g:
            if len(l) < len(cab) or num(l[0]) is None or num(l[-1]) is None: continue  # linha com célula a mais: pontos = última
            nome = l[1]
            if nome in vistos:  # trocou de equipe no meio do ano: fica a última
                next(p for p in out['pilotos'] if p['nome'] == nome)['equipe'] = l[2]
                continue
            vistos.add(nome)
            item = {'pos': int(num(l[0])), 'nome': nome, 'equipe': l[2], 'marca': l[3], 'pontos': num(l[-1])}
            v = sum(1 for x in l[4:-1] if x.strip() == '1')
            if v: item['vitorias'] = v
            out['pilotos'].append(item)
        break
    for g in tabelas(S.get("Teams' Championship", '')):
        cab = next((l for l in g if l[:2] == ['Pos', 'Team']), None)
        if not cab: continue
        for l in g[g.index(cab) + 1:]:
            if len(l) >= 3 and num(l[0]) is not None and num(l[-1]) is not None:
                out['equipes'].append({'pos': int(num(l[0])), 'nome': l[1], 'pontos': num(l[-1])})
        break
    for g in tabelas(S.get('Teams and drivers', '')):
        cab = next((l for l in g if 'Drivers' in l and 'Team' in l), None)
        if not cab: continue
        for l in g[g.index(cab) + 1:]:
            if len(l) < len(cab) - 1: continue
            d, t, c = l[cab.index('Drivers')], l[cab.index('Team')], l[cab.index('Car')]
            if d and d not in ('TBA', 'TBC') and d not in [p['nome'] for p in out['inscritos']['pilotos']]:
                out['inscritos']['pilotos'].append({'nome': d, 'equipe': t, 'carro': c})
            if t and t not in [x['nome'] for x in out['inscritos']['equipes']]:
                out['inscritos']['equipes'].append({'nome': t, 'carro': c})
    return out


# ---------------------------------------------------------------- NASCAR Cup Series (Wikipédia)
def nascar_temporada(ano):
    pag = f'{ano}_NASCAR_Cup_Series'
    S = wiki_secao(pag, ['Race results', "Drivers' championship", "Manufacturers' championship", 'Chartered teams', 'Full-time chartered teams'])
    out = {'resultados': {}, 'pilotos': [], 'construtores': [], 'inscritos': {'pilotos': [], 'equipes': []}}
    # equipe e marca de cada piloto (tabela de equipes com contrato)
    eq = {}
    for g in tabelas(S.get('Chartered teams', '') or S.get('Full-time chartered teams', '')):
        cab = next((l for l in g if 'Driver' in l and 'Team' in l), None)
        if not cab: continue
        for l in g[g.index(cab) + 1:]:
            if len(l) < len(cab): continue
            d = re.sub(r'\s+\d+$', '', l[cab.index('Driver')]).strip()  # 'Alex Bowman 32' (nota) vira 'Alex Bowman'
            t, m, n = l[cab.index('Team')], l[cab.index('Manufacturer')], l[cab.index('No.')]
            if d and d not in eq:
                eq[d] = {'equipe': t, 'marca': m, 'numero': n}
                out['inscritos']['pilotos'].append({'nome': d, 'equipe': t, 'carro': m, 'numero': n})
            if t and t not in [x['nome'] for x in out['inscritos']['equipes']]:
                out['inscritos']['equipes'].append({'nome': t, 'carro': m})
    for g in tabelas(S.get('Race results', '')):
        cab = next((l for l in g if 'Winning driver' in l), None)
        if not cab: continue
        for l in g[g.index(cab) + 1:]:
            if len(l) != len(cab) or num(l[0]) is None: continue
            w = l[cab.index('Winning driver')]
            if not w: continue
            out['resultados'][int(num(l[0]))] = {'vencedor': w, 'marca': l[cab.index('Manufacturer')],
                                                'pole': l[cab.index('Pole position')], 'mais_voltas': l[cab.index('Most laps led')]}
    for g in tabelas(S.get("Drivers' championship", '')):
        cab = next((l for l in g if l[:2] == ['Pos.', 'Driver'] and 'Pts.' in l), None)
        if not cab: continue
        ip = cab.index('Pts.')
        for l in g[g.index(cab) + 1:]:
            if l[:2] == ['Pos.', 'Driver']: continue  # cabeçalho repetido (depois do corte do Chase)
            if len(l) <= ip or num(l[0]) is None or num(l[ip]) is None: continue
            nome = re.sub(r'\s*\((?:R|i)\)$', '', l[1]).strip(); info = eq.get(nome, eq.get(l[1], {}))
            item = {'pos': int(num(l[0])), 'nome': nome, 'equipe': info.get('equipe', ''), 'marca': info.get('marca', ''), 'pontos': num(l[ip])}
            v = sum(1 for x in l[2:ip] if re.sub(r'[^0-9]', '', x) == '1')
            if v: item['vitorias'] = v
            out['pilotos'].append(item)
        break
    for g in tabelas(S.get("Manufacturers' championship", '')):
        cab = next((l for l in g if l[:2] == ['Pos', 'Manufacturer']), None)
        if not cab: continue
        for l in g[g.index(cab) + 1:]:
            if len(l) >= 4 and num(l[0]) is not None:
                out['construtores'].append({'pos': int(num(l[0])), 'nome': l[1], 'vitorias': num(l[2]), 'pontos': num(l[3])})
        break
    return out


# ---------------------------------------------------------------- IMSA (Wikipédia)
IMSA_CLASSES = [('GTP', 'Grand Touring Prototype (GTP)'), ('LMP2', 'Le Mans Prototype 2 (LMP2)'),
                ('GTDPRO', 'GT Daytona Pro (GTD Pro)'), ('GTD', 'GT Daytona (GTD)')]


def _secoes_em_ordem(pagina):
    wiki_secao(pagina, [])  # baixa e guarda
    h = _paginas.get(pagina, '')
    partes = re.split(r'<h[2-5][^>]*>(.*?)</h[2-5]>', h, flags=re.S)
    return [(texto(partes[i]), partes[i + 1]) for i in range(1, len(partes) - 1, 2)]


def _separa_pilotos(lista):
    """'Nick Yelloly / Renger van der Zande' (carro dividido) vira uma linha por piloto, com a mesma posição."""
    out = []
    for x in lista:
        for n in [p.strip() for p in x['nome'].split(' / ') if p.strip()]:
            out.append({**x, 'nome': n})
    return out


def imsa_temporada(ano):
    secs = _secoes_em_ordem(f'{ano}_IMSA_SportsCar_Championship')
    titulos = [t for t, _ in secs]
    out = {'resultados': {}, 'classificacao': {}, 'inscritos': {}}
    corpo = dict(secs)
    # vencedores: a tabela vem em pares de linhas (equipe, depois pilotos) por etapa
    for g in tabelas(corpo.get('Race results', '')):
        cab = g[0] if g else []
        if 'GTP Winning Team' not in cab:
            continue
        col = {k: cab.index(n) for k, n in (('GTP', 'GTP Winning Team'), ('LMP2', 'LMP2 Winning Team'), ('GTDPRO', 'GTD Pro Winning Team'), ('GTD', 'GTD Winning Team')) if n in cab}
        linhas = [l for l in g[1:] if l and num(l[0]) is not None]
        for a, b in zip(linhas[0::2], linhas[1::2]):
            rnd = int(num(a[0])); r = {}
            for k, i in col.items():
                if len(a) > i and a[i] and not re.search(r'did not|not participate|^—$', a[i], re.I):
                    r[k] = {'carro': a[i], 'pilotos': b[i] if len(b) > i else ''}
            if r: out['resultados'][rnd] = r
    # classificações: Drivers' / Teams' / Manufacturers' têm subseções com o mesmo nome; vale a ordem
    def bloco(grupo):
        if grupo not in titulos: return {}
        i = titulos.index(grupo) + 1; d = {}
        while i < len(secs) and secs[i][0].startswith('Standings:'):
            for k, n in IMSA_CLASSES:
                if n in secs[i][0] or (k == 'GTD' and secs[i][0].endswith('(GTD)')):
                    d[k] = secs[i][1]
            i += 1
        return d
    pil, fab = bloco("Drivers' Championships"), bloco("Manufacturers' Championships")
    c = out['classificacao']
    for k, _ in IMSA_CLASSES:
        c[f'{k.lower()}_pilotos'] = _separa_pilotos(classificacao(pil.get(k, ''), 'Drivers'))
        if k != 'LMP2':
            c[f'{k.lower()}_fabricantes'] = classificacao(fab.get(k, ''), 'Manufacturer')
    # inscritos da classe GTP (temporada ainda zerada)
    for g in tabelas(corpo.get('Grand Touring Prototype (GTP)', '')):
        cab = g[0] if g else []
        if 'Team' not in cab or 'Drivers' not in cab:
            continue
        it, idr = cab.index('Team'), cab.index('Drivers')
        ich = cab.index('Chassis') if 'Chassis' in cab else None
        pilotos, equipes = [], []
        for l in g[1:]:
            if len(l) <= idr: continue
            e = re.sub(r'\[.*?\]', '', l[it]).strip(); d = re.sub(r'\[.*?\]', '', l[idr]).strip()
            if d and d not in ('TBA', 'TBC') and d not in [p['nome'] for p in pilotos]:
                pilotos.append({'nome': d, 'equipe': e})
            if e and e not in [x['nome'] for x in equipes]:
                equipes.append({'nome': e, 'carro': l[ich] if ich is not None else ''})
        out['inscritos']['GTP'] = {'pilotos': pilotos, 'equipes': equipes}
        break
    return out


def f1_inscritos(ano):
    S = wiki_secao(f'{ano}_Formula_One_World_Championship', ['Entries'])
    pilotos, equipes = [], []
    for g in tabelas(S.get('Entries', '')):
        cab = g[1] if len(g) > 1 else []
        if 'Driver name' not in cab:
            continue
        ic, idr = g[0].index('Constructor'), cab.index('Driver name')
        for l in g[2:]:
            if len(l) <= idr: continue
            c = re.sub(r'\[.*?\]', '', l[ic]).strip(); d = re.sub(r'\[.*?\]', '', l[idr]).strip()
            if d and d not in ('TBA', 'TBC'): pilotos.append({'nome': d, 'equipe': c})
            if c and c not in [x['nome'] for x in equipes]: equipes.append({'nome': c})
    return {'pilotos': pilotos, 'equipes': equipes}


# ---------------------------------------------------------------- montagem

# ---------------------------------------------------------------- WEC: horário de largada (site oficial)
# Cada página de etapa em fiawec.com traz a programação em schema.org (JSON-LD). O horário vem na hora
# LOCAL do circuito (o fuso escrito no fim é sempre o de Paris e não vale): convertemos pelo fuso da pista.
# Corrida ainda sem horário aparece como 00:00 e é ignorada.
FUSO = {'lusail': 'Asia/Qatar', 'imola': 'Europe/Rome', 'silverstone': 'Europe/London', 'spa': 'Europe/Brussels',
        'le-mans': 'Europe/Paris', 'interlagos': 'America/Sao_Paulo', 'cota': 'America/Chicago', 'fuji': 'Asia/Tokyo',
        'bahrain': 'Asia/Bahrain', 'monza': 'Europe/Rome', 'barcelona': 'Europe/Madrid', 'portimao': 'Europe/Lisbon'}
WEC_SITE = 'https://www.fiawec.com'


def get_texto(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=30) as r:
        return r.read().decode('utf-8', 'replace')


def wec_largadas(anos):
    """{'AAAA-MM-DD': 'AAAA-MM-DDTHH:MM' (hora local)} de cada corrida do WEC com horário divulgado."""
    slugs = set()
    for pg in ['/en'] + [f'/en/season/{a}' for a in anos]:
        try: slugs |= set(re.findall(r'href="(/en/race/[a-z0-9-]+-(?:%s))"' % '|'.join(map(str, anos)), get_texto(WEC_SITE + pg)))
        except Exception as e: log('WEC site', pg, e)
    out = {}
    for sl in sorted(slugs):
        try: h = get_texto(WEC_SITE + sl)
        except Exception as e: log('WEC site', sl, e); continue
        m = re.search(r'#Race",\s*"name":\s*"Race[^"]*",\s*"startDate":\s*"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})', h)
        if m and m.group(2) != '00:00':
            out[m.group(1)] = f'{m.group(1)}T{m.group(2)}'
        time.sleep(1)
    return out


def local_para_utc(local, circuito):
    tz = FUSO.get(circuito)
    if not tz: return None
    d = datetime.fromisoformat(local).replace(tzinfo=ZoneInfo(tz))
    return d.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def aplicar_largadas_wec(cal, est, forcar=False):
    """Preenche 'hora' (UTC) nas etapas do WEC. Consulta o site no máximo a cada 6 h; guarda no estado."""
    if forcar or time.time() - est.get('wec_largadas_em', 0) > 6 * 3600:
        try:
            novo = wec_largadas((2026, 2027))
            if novo: est['wec_largadas'] = {**est.get('wec_largadas', {}), **novo}
            est['wec_largadas_em'] = time.time()
        except Exception as e: log('WEC largadas', e)
    lg = est.get('wec_largadas', {})
    for ano in ('2026', '2027'):
        for e in cal.get(f'wec_{ano}', {}).get('etapas', []):
            if e.get('hora'): continue
            # nas provas de 24 h o nosso calendário guarda o dia da chegada; a largada é na véspera
            ontem = (date.fromisoformat(e['data']) - timedelta(days=1)).isoformat()
            dia = e['data'] if e['data'] in lg else ontem if ontem in lg else None
            if not dia: continue
            u = local_para_utc(lg[dia], e['circuito'])
            if u: e['hora'] = u
        # Le Mans também está nas 24 Horas: usa o mesmo horário
        for e in cal.get(f'h24_{ano}', {}).get('etapas', []):
            if e.get('tambem') == 'WEC' and not e.get('hora'):
                w = next((x for x in cal.get(f'wec_{ano}', {}).get('etapas', []) if x['circuito'] == e['circuito'] and x.get('hora')), None)
                if w: e['hora'] = w['hora']


# ---------------------------------------------------------------- Pendências (viram aviso no GitHub)
def pendencias(cal, hoje):
    """O que falta e não dá para buscar sozinho: horário de largada nos próximos 30 dias e vencedor das 24 Horas."""
    out = []
    nomes = {'f1': 'F1', 'wec': 'WEC', 'h24': '24 Horas'}
    for k, b in cal.items():
        if k.startswith('_'): continue
        serie = nomes.get(k.split('_')[0], k)
        for e in b.get('etapas', []):
            if e.get('tambem'): continue  # Le Mans nas 24 Horas segue o WEC
            nome = e.get('evento') or f"GP {e.get('gp')}"
            d = date.fromisoformat(e['data'])
            if hoje <= d <= hoje + timedelta(days=30) and not e.get('hora'):
                out.append((f'Falta horário de largada: {nome} ({serie}, {e["data"]})',
                            f'A prova {nome} ({serie}) é em {e["data"]} e ainda não tem horário de largada no calendário. '
                            'Sem ele, o lembrete "1 hora antes da largada" sai às 9h do dia.'))
            if k.startswith('h24') and d + timedelta(days=1) <= hoje <= d + timedelta(days=21) and not e.get('vencedor'):
                out.append((f'Falta vencedor: {nome} ({e["data"]})',
                            f'A prova {nome} terminou em {e["data"]} e o vencedor ainda não está no calendário.'))
    return out

def montar(est=None, forcar=False):
    cal = json.load(open(CAL))
    aplicar_largadas_wec(cal, est if est is not None else {}, forcar)
    dados = {'versao': 1, 'fontes': {'F1': 'Jolpica F1 API (api.jolpi.ca)', 'WEC': 'Wikipédia (CC BY-SA 4.0)'},
             'calendarios': cal, 'resultados': {}, 'classificacao': {},
             # link que vai junto quando alguém compartilha uma ficha (trocar pelo da App Store após a aprovação)
             'linkApp': LINK_APP}
    for ano in (2026, 2027):
        try:
            f = f1_temporada(ano)
        except Exception as e:
            log('F1', ano, 'falhou:', e); f = None
        if f is not None:
            for rnd, r in f['resultados'].items():
                dados['resultados'][f'F1-{ano}-{rnd}'] = r
            bloco = {'pilotos': f['pilotos'], 'construtores': f['construtores'], 'rodada': f['rodada'],
                     'total': len(cal[f'f1_{ano}']['etapas'])}
            if not f['pilotos']:
                try: bloco['inscritos'] = f1_inscritos(ano)
                except Exception as e: log('F1 inscritos', ano, e)
            dados['classificacao'][f'F1-{ano}'] = bloco
            for e in cal[f'f1_{ano}']['etapas']:
                h = f['horarios'].get(e['r'])
                if h and h['corrida'][:10] == e['data']:  # só se a data bate com o nosso calendário
                    e['hora'] = h['corrida']; e['sessoes'] = h['sessoes']
        try:
            w = wec_temporada(ano)
        except Exception as e:
            log('WEC', ano, 'falhou:', e); w = None
        if w is not None:
            for rnd, r in w['resultados'].items():
                dados['resultados'][f'WEC-{ano}-{rnd}'] = r
            dados['classificacao'][f'WEC-{ano}'] = {k: w[k] for k in ('hypercar_pilotos', 'hypercar_fabricantes', 'lmgt3_pilotos', 'lmgt3_equipes')}
            dados['classificacao'][f'WEC-{ano}'].update(rodada=len(w['resultados']), total=len(cal[f'wec_{ano}']['etapas']))
            if not w['hypercar_pilotos']:
                dados['classificacao'][f'WEC-{ano}']['inscritos'] = w['inscritos']
        if f'imsa_{ano}' in cal:
            try:
                im = imsa_temporada(ano)
            except Exception as e:
                log('IMSA', ano, 'falhou:', e); im = None
            if im is not None:
                for rnd, r in im['resultados'].items():
                    dados['resultados'][f'IMSA-{ano}-{rnd}'] = r
                bloco = dict(im['classificacao'], rodada=len(im['resultados']), total=len(cal[f'imsa_{ano}']['etapas']))
                if not bloco.get('gtp_pilotos'): bloco['inscritos'] = im['inscritos']
                dados['classificacao'][f'IMSA-{ano}'] = bloco
                for e in cal[f'imsa_{ano}']['etapas']:
                    r = im['resultados'].get(e['r'], {})
                    if r.get('GTP'): e['vencedor'] = r['GTP']['pilotos'].replace(' / ', ' · ')
                    elif r: e['vencedor'] = next(iter(r.values()))['pilotos'].replace(' / ', ' · ')
        if f'motogp_{ano}' in cal:
            try:
                mg = motogp_temporada(ano)
            except Exception as e:
                log('MotoGP', ano, 'falhou:', e); mg = None
            if mg is not None:
                for rnd, r in mg['resultados'].items():
                    dados['resultados'][f'MotoGP-{ano}-{rnd}'] = r
                bloco = {'pilotos': mg['pilotos'], 'construtores': mg['construtores'], 'equipes': mg['equipes'],
                         'rodada': len(mg['resultados']),
                         # GP cancelado (ex.: Austrália 2026, só a sprint) não conta no total
                         'total': len([e for e in cal[f'motogp_{ano}']['etapas'] if 'cancelado' not in e.get('nota', '')])}
                if not mg['pilotos']: bloco['inscritos'] = mg['inscritos']
                dados['classificacao'][f'MotoGP-{ano}'] = bloco
                for e in cal[f'motogp_{ano}']['etapas']:
                    r = mg['resultados'].get(e['r'])
                    if r: e['vencedor'] = r['vencedor']
        for pre, cat in (('moto2', 'Moto2'), ('moto3', 'Moto3')):
            if f'{pre}_{ano}' not in cal: continue
            try:
                mm = moto23_temporada(cat, ano)
            except Exception as e:
                log(cat, ano, 'falhou:', e); continue
            for rnd, r in mm['resultados'].items():
                dados['resultados'][f'{cat.upper()}-{ano}-{rnd}'] = r
            bloco = {'pilotos': mm['pilotos'], 'construtores': mm['construtores'], 'equipes': mm['equipes'],
                     'rodada': len(mm['resultados']),
                     'total': len([e for e in cal[f'{pre}_{ano}']['etapas'] if 'cancelad' not in e.get('nota', '')])}
            if not mm['pilotos']: bloco['inscritos'] = mm['inscritos']
            dados['classificacao'][f'{cat.upper()}-{ano}'] = bloco
            for e in cal[f'{pre}_{ano}']['etapas']:
                r = mm['resultados'].get(e['r'])
                if r: e['vencedor'] = r['vencedor']
        if f'wrc_{ano}' in cal:
            try:
                wr = wrc_temporada(ano)
            except Exception as e:
                log('WRC', ano, 'falhou:', e); wr = None
            if wr is not None:
                for rnd, r in wr['resultados'].items():
                    dados['resultados'][f'WRC-{ano}-{rnd}'] = r
                bloco = {'pilotos': wr['pilotos'], 'navegadores': wr['navegadores'], 'construtores': wr['construtores'],
                         'rodada': len(wr['resultados']),
                         'total': len(cal[f'wrc_{ano}']['etapas'])}  # o rali cancelado (Arábia 2026) nem entra no calendário
                if not wr['pilotos']: bloco['inscritos'] = wr['inscritos']
                dados['classificacao'][f'WRC-{ano}'] = bloco
                for e in cal[f'wrc_{ano}']['etapas']:
                    r = wr['resultados'].get(str(e['r'])) or wr['resultados'].get(e['r'])
                    if r: e['vencedor'] = r['vencedor']
        if f'stock_{ano}' in cal:
            try:
                sc = stock_temporada(ano)
            except Exception as e:
                log('Stock', ano, 'falhou:', e); sc = None
            if sc is not None:
                for rnd, r in sc['resultados'].items():
                    dados['resultados'][f'Stock-{ano}-{rnd}'] = r
                bloco = {'pilotos': sc['pilotos'], 'equipes': sc['equipes'], 'rodada': len(sc['resultados']),
                         'total': len(cal[f'stock_{ano}']['etapas'])}
                if not sc['pilotos']: bloco['inscritos'] = sc['inscritos']
                dados['classificacao'][f'Stock-{ano}'] = bloco
                for e in cal[f'stock_{ano}']['etapas']:
                    r = sc['resultados'].get(e['r'])
                    if not r: continue
                    ws = [c['vencedor'] for c in r['corridas']]
                    e['vencedor'] = ws[0] if len(ws) == 1 else ' / '.join(ws)
        if f'nascar_{ano}' in cal:
            try:
                nc = nascar_temporada(ano)
            except Exception as e:
                log('NASCAR', ano, 'falhou:', e); nc = None
            if nc is not None:
                for rnd, r in nc['resultados'].items():
                    dados['resultados'][f'NASCAR-{ano}-{rnd}'] = r
                bloco = {'pilotos': nc['pilotos'], 'construtores': nc['construtores'], 'rodada': len(nc['resultados']),
                         'total': len(cal[f'nascar_{ano}']['etapas'])}
                if not nc['pilotos']: bloco['inscritos'] = nc['inscritos']
                dados['classificacao'][f'NASCAR-{ano}'] = bloco
                for e in cal[f'nascar_{ano}']['etapas']:
                    r = nc['resultados'].get(e['r'])
                    if r: e['vencedor'] = r['vencedor']
    # NASCAR Brasil: a página da Wikipédia de 2026 parou no meio do ano; classificação final fixa, conferida
    # com a classificação oficial da NASCAR Brasil (29/11/2026), em servidor/nascarbr_2026.json
    fixo = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'nascarbr_2026.json')
    if 'nascarbr_2026' in cal and os.path.exists(fixo):
        dados['classificacao']['NASCARBR-2026'] = json.load(open(fixo, encoding='utf-8'))
        dados['fontes']['NASCARBR'] = 'NASCAR Brasil e Wikipédia (CC BY-SA 4.0)'
    # IndyCar 2026 encerrada: classificação final da Wikipédia (temporada 2026), em servidor/indy_2026.json
    fixo = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'indy_2026.json')
    if 'indy_2026' in cal and os.path.exists(fixo):
        dados['classificacao']['INDY-2026'] = json.load(open(fixo, encoding='utf-8'))
        dados['fontes']['INDY'] = 'Wikipédia (temporada 2026 da IndyCar, CC BY-SA 4.0)'
    # GT World Challenge Europe 2026 encerrado: classificação geral da Wikipédia, em servidor/gtwc_2026.json
    fixo = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'gtwc_2026.json')
    if 'gtwc_2026' in cal and os.path.exists(fixo):
        dados['classificacao']['GTWC-2026'] = json.load(open(fixo, encoding='utf-8'))
        dados['fontes']['GTWC'] = 'Wikipédia (temporada 2026 do GT World Challenge Europe, CC BY-SA 4.0)'
    # DTM 2026 encerrado: classificação final da Wikipédia (temporada 2026), em servidor/dtm_2026.json
    fixo = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'dtm_2026.json')
    if 'dtm_2026' in cal and os.path.exists(fixo):
        dados['classificacao']['DTM-2026'] = json.load(open(fixo, encoding='utf-8'))
        dados['fontes']['DTM'] = 'Wikipédia (temporada 2026 do DTM, CC BY-SA 4.0)'
    # ELMS 2026 encerrado: classificação final das 4 classes (Wikipédia, conferida com o site oficial), em servidor/elms_2026.json
    fixo = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'elms_2026.json')
    if 'elms_2026' in cal and os.path.exists(fixo):
        dados['classificacao']['ELMS-2026'] = json.load(open(fixo, encoding='utf-8'))
        dados['fontes']['ELMS'] = 'European Le Mans Series (site oficial) e Wikipédia (CC BY-SA 4.0)'
    # Super GT 2026 encerrado: classificação final de GT500 e GT300 (site oficial supergt.net, conferido com a Wikipédia), em servidor/supergt_2026.json
    fixo = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'supergt_2026.json')
    if 'supergt_2026' in cal and os.path.exists(fixo):
        dados['classificacao']['SGT-2026'] = json.load(open(fixo, encoding='utf-8'))
        dados['fontes']['SGT'] = 'Super GT (site oficial) e Wikipédia (CC BY-SA 4.0)'
    # Supercars 2026 encerrada: classificação final de pilotos e equipes (site oficial supercars.com, conferido com a Wikipédia), em servidor/supercars_2026.json
    fixo = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'supercars_2026.json')
    if 'supercars_2026' in cal and os.path.exists(fixo):
        dados['classificacao']['SUPERCARS-2026'] = json.load(open(fixo, encoding='utf-8'))
        dados['fontes']['SUPERCARS'] = 'Supercars (site oficial) e Wikipédia (CC BY-SA 4.0)'
    # Copa Truck 2026 encerrada: Super Truck Pro, Super Truck Elite e montadoras (planilha oficial de pontuação CBA/Copa Truck, conferida com o Mecânica Online e a Wikipédia), em servidor/copatruck_2026.json
    fixo = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'copatruck_2026.json')
    if 'copatruck_2026' in cal and os.path.exists(fixo):
        dados['classificacao']['TRUCK-2026'] = json.load(open(fixo, encoding='utf-8'))
        dados['fontes']['TRUCK'] = 'Copa Truck (pontuação oficial), Mecânica Online e Wikipédia (CC BY-SA 4.0)'
    # Fórmula Truck 2026 encerrada: Campeonato Interestadual, classes F-Truck e GT Truck (ranking oficial do site formulatruck.com.br, conferido com O Paraná), em servidor/formulatruck_2026.json
    fixo = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'formulatruck_2026.json')
    if 'formulatruck_2026' in cal and os.path.exists(fixo):
        dados['classificacao']['FTRUCK-2026'] = json.load(open(fixo, encoding='utf-8'))
        dados['fontes']['FTRUCK'] = 'Fórmula Truck (ranking oficial) e O Paraná'
    # Turismo Nacional 2026 encerrada: Overall A e B (ranking oficial do site velocigroup.com.br/turismo-nacional, com a cronometragem oficial), em servidor/turismonacional_2026.json
    fixo = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'turismonacional_2026.json')
    if 'turismonacional_2026' in cal and os.path.exists(fixo):
        dados['classificacao']['TN-2026'] = json.load(open(fixo, encoding='utf-8'))
        dados['fontes']['TN'] = 'Turismo Nacional (ranking oficial) e cronometragem oficial (Chronon)'
    # Fórmula 4 Brasil 2026 encerrada: pilotos, rookies e equipes (classificação oficial da CBA, conferida com a Wikipédia), em servidor/f4brasil_2026.json
    fixo = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'f4brasil_2026.json')
    if 'f4brasil_2026' in cal and os.path.exists(fixo):
        dados['classificacao']['F4BR-2026'] = json.load(open(fixo, encoding='utf-8'))
        dados['fontes']['F4BR'] = 'CBA (classificação oficial) e Wikipédia (CC BY-SA 4.0)'
    # Fórmula E 2025–26 (12ª temporada, chamada de 2026 no app) encerrada: classificação da Wikipédia, em servidor/fe_2026.json
    fixo = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'fe_2026.json')
    if 'fe_2026' in cal and os.path.exists(fixo):
        dados['classificacao']['FE-2026'] = json.load(open(fixo, encoding='utf-8'))
        dados['fontes']['FE'] = 'Wikipédia (temporada 2025–26 da Fórmula E, CC BY-SA 4.0)'
    # Porsche Supercup 2026 encerrada: classificação da Wikipédia (temporada 2026), em servidor/supercup_2026.json
    fixo = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'supercup_2026.json')
    if 'supercup_2026' in cal and os.path.exists(fixo):
        dados['classificacao']['SUPERCUP-2026'] = json.load(open(fixo, encoding='utf-8'))
        dados['fontes']['SUPERCUP'] = 'Wikipédia (temporada 2026 da Porsche Supercup, CC BY-SA 4.0)'
    # Porsche Cup Brasil 2026 encerrada: planilha oficial de pontuação final, em servidor/pcb_2026.json
    fixo = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'pcb_2026.json')
    if 'pcb_2026' in cal and os.path.exists(fixo):
        dados['classificacao']['PCB-2026'] = json.load(open(fixo, encoding='utf-8'))
        dados['fontes']['PCB'] = 'Porsche Cup Brasil (planilha oficial de pontuação final 2026)'
    # Fórmula 2 e Fórmula 3 2026 encerradas: classificação da Wikipédia (temporadas 2026), em servidor/f2_2026.json e f3_2026.json
    for pre, serie, nome in (('f2', 'F2', 'FIA Fórmula 2'), ('f3', 'F3', 'FIA Fórmula 3')):
        fixo = os.path.join(os.path.dirname(os.path.abspath(__file__)), f'{pre}_2026.json')
        if f'{pre}_2026' in cal and os.path.exists(fixo):
            dados['classificacao'][f'{serie}-2026'] = json.load(open(fixo, encoding='utf-8'))
            dados['fontes'][serie] = f'Wikipédia (temporada 2026 da {nome}, CC BY-SA 4.0)'
    dados['fontes']['Stock'] = 'Wikipédia (CC BY-SA 4.0)'
    dados['fontes']['NASCAR'] = 'Wikipédia (CC BY-SA 4.0)'
    dados['fontes']['IMSA'] = 'Wikipédia (CC BY-SA 4.0)'
    dados['fontes']['MotoGP'] = 'Wikipédia (CC BY-SA 4.0)'
    dados['fontes']['MOTO2'] = 'Wikipédia (CC BY-SA 4.0)'
    dados['fontes']['MOTO3'] = 'Wikipédia (CC BY-SA 4.0)'
    dados['fontes']['WRC'] = 'Wikipédia (CC BY-SA 4.0)'
    # vencedor no próprio calendário (o app já mostra "Vencedor:" a partir dele)
    for chave, serie in (('f1_2026', 'F1'), ('f1_2027', 'F1'), ('wec_2026', 'WEC'), ('wec_2027', 'WEC')):
        ano = chave[-4:]
        for e in cal[chave]['etapas']:
            r = dados['resultados'].get(f"{serie}-{ano}-{e['r']}")
            if not r: continue
            if serie == 'F1' and r['podio'][0]: e['vencedor'] = r['podio'][0]['nome']
            if serie == 'WEC' and r.get('hypercar'): e['vencedor'] = r['hypercar']['pilotos'].replace(' / ', ' · ')
    # grids das 24 Horas (classe principal), um arquivo por prova em servidor/grids/<SERIE>-<ANO>-<ETAPA>.json
    dados['grids'] = {}
    for f in sorted(glob.glob(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'grids', '*-*-*.json'))):
        try: dados['grids'][os.path.basename(f)[:-5]] = json.load(open(f))
        except Exception as e: log('grid', f, e)
    # 24 Horas: Le Mans herda o vencedor do WEC; as outras provas têm o vencedor anotado no calendário
    for ano in ('2026', '2027'):
        for e in cal.get(f'h24_{ano}', {}).get('etapas', []):
            if e.get('tambem') == 'WEC' and not e.get('vencedor'):
                w = next((x for x in cal[f'wec_{ano}']['etapas'] if x['circuito'] == e['circuito'] and x.get('vencedor')), None)
                if w: e['vencedor'] = w['vencedor']
    # horários das sessões (treinos, classificação, sprint, corrida) das fontes oficiais
    try:
        import sessoes
        sessoes.aplicar(dados['calendarios'], est if est is not None else {}, log, forcar)
    except Exception as e:
        log('sessões: erro', e)
    return dados


def fim_de_semana(cal, hoje):
    for k, b in cal.items():  # F1, WEC e 24 Horas
        if k.startswith('_'): continue
        for e in b.get('etapas', []):
            d = date.fromisoformat(e['data'])
            if d - timedelta(days=3) <= hoje <= d + timedelta(days=1):
                return True
    return False


# ---------------------------------------------------------------- Previsão do tempo (MET Norway, CC BY 4.0)
# api.met.no: grátis, uso comercial permitido, exige identificação no User-Agent e crédito "MET Norway".
# Cobre ~10 dias. Só consulta as pistas com corrida nos próximos 10 dias; no máximo a cada hora.
COORD = os.path.join(RAIZ, 'coordenadas.json')
MET = 'https://api.met.no/weatherapi/locationforecast/2.0/compact'
UA_MET = {'User-Agent': 'TrackBase/1.0 https://trackbaseapp.com'}
GRAVIDADE = ['clearsky', 'fair', 'partlycloudy', 'cloudy', 'fog', 'lightrain', 'lightrainshowers', 'rain', 'rainshowers',
             'lightsleet', 'sleet', 'lightsnow', 'snow', 'heavyrain', 'heavyrainshowers', 'lightrainandthunder',
             'rainandthunder', 'rainshowersandthunder', 'heavyrainandthunder']


def _grav(sim):
    b = (sim or '').split('_')[0]
    return GRAVIDADE.index(b) if b in GRAVIDADE else 3


def previsao_pista(lat, lon, tz, dias):
    """Resumo por dia (data local da pista) e hora a hora (UTC) só nos dias pedidos."""
    req = urllib.request.Request(f'{MET}?lat={lat:.4f}&lon={lon:.4f}', headers=UA_MET)
    with urllib.request.urlopen(req, timeout=30) as r:
        serie = json.load(r)['properties']['timeseries']
    z = ZoneInfo(tz)
    porDia, horas = {}, []
    for i, p in enumerate(serie):
        t = datetime.fromisoformat(p['time'].replace('Z', '+00:00'))
        loc = t.astimezone(z); d = loc.date().isoformat()
        if d not in dias:
            continue
        det = p['data']['instant']['details']
        bloco = p['data'].get('next_1_hours') or p['data'].get('next_6_hours') or {}
        um = 'next_1_hours' in p['data']
        sim = bloco.get('summary', {}).get('symbol_code')
        chuva = bloco.get('details', {}).get('precipitation_amount')
        dia = porDia.setdefault(d, {'max': -99, 'min': 99, 'chuva': 0.0, 'vento': 0, 'sim': None, 'g': -1, '_h': set()})
        dia['max'] = max(dia['max'], det['air_temperature']); dia['min'] = min(dia['min'], det['air_temperature'])
        dia['vento'] = max(dia['vento'], det.get('wind_speed', 0))
        # chuva: soma blocos sem sobrepor (hora a hora quando há; senão de 6 em 6 h)
        if chuva is not None:
            cob = range(loc.hour, loc.hour + (1 if um else 6))
            if not any(h in dia['_h'] for h in cob):
                dia['chuva'] += chuva; dia['_h'].update(cob)
        # símbolo do dia: o mais "grave" entre 9 h e 21 h (o que importa para a corrida)
        if sim and 9 <= loc.hour <= 21 and _grav(sim) > dia['g']:
            dia['sim'], dia['g'] = sim, _grav(sim)
        if um and sim:
            horas.append([t.strftime('%Y-%m-%dT%H:00Z'), round(det['air_temperature']), sim, round(chuva or 0, 1)])
    out = {}
    for d, v in porDia.items():
        out[d] = {'max': round(v['max']), 'min': round(v['min']), 'chuva': round(v['chuva'], 1),
                  'vento': round(v['vento'] * 3.6), 'sim': v['sim'] or 'cloudy'}
    return {'dias': out, 'horas': horas}


def tempo(cal, antigo, est, forcar=False):
    """{circuito: {dias, horas, em}} para as pistas com corrida entre hoje e daqui a 10 dias."""
    ant = (antigo or {}).get('tempo') or {}
    if not forcar and time.time() - est.get('tempo_ts', 0) < 3600:
        return ant
    try:
        coord = json.load(open(COORD))
    except Exception as e:
        log('tempo: sem coordenadas', e); return ant
    hoje = date.today(); fim = hoje + timedelta(days=10)
    alvo = {}
    for bloco in cal.values():
        for e in (bloco or {}).get('etapas', []) if isinstance(bloco, dict) else []:
            try: d = date.fromisoformat(e['data'])
            except Exception: continue
            ini = d - timedelta(days=3)
            if d >= hoje and ini <= fim and e.get('circuito') in coord:
                s = alvo.setdefault(e['circuito'], set())
                for k in range((d - ini).days + 1): s.add((ini + timedelta(days=k)).isoformat())
    novo = {}
    for c, dias in alvo.items():
        try:
            k = coord[c]; novo[c] = {**previsao_pista(k['lat'], k['lon'], k['tz'], dias), 'em': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%MZ')}
            time.sleep(0.5)
        except Exception as ex:
            log('tempo: falhou', c, ex)
            if c in ant: novo[c] = ant[c]
    est['tempo_ts'] = time.time()
    log('tempo: previsão de', len(novo), 'pistas')
    return novo


def main():
    forcar = '--forcar' in sys.argv
    est = json.load(open(ESTADO)) if os.path.exists(ESTADO) else {}
    cal = json.load(open(CAL))
    fds = fim_de_semana(cal, date.today())
    intervalo = 5 * 60 - 30 if fds else 6 * 3600
    if not forcar and time.time() - est.get('ultima', 0) < intervalo:
        return
    dados = montar(est, forcar)
    _ant = json.load(open(SAIDA)) if os.path.exists(SAIDA) else None
    dados['tempo'] = tempo(cal, _ant, est, forcar)
    # pendências para o aviso no GitHub (o workflow abre/fecha os avisos a partir deste arquivo)
    pend = os.environ.get('TRACKBASE_PENDENCIAS')
    if pend:
        json.dump([{'titulo': t, 'texto': x} for t, x in pendencias(dados['calendarios'], date.today())], open(pend, 'w'), ensure_ascii=False, indent=1)
    corpo = json.dumps({k: v for k, v in dados.items()}, ensure_ascii=False, sort_keys=True)
    h = hashlib.sha256(corpo.encode()).hexdigest()
    agora = datetime.now(timezone.utc).isoformat(timespec='seconds')
    est['ultima'] = time.time(); est['verificado'] = agora; est['fim_de_semana'] = fds
    # se alguma fonte falhou e veio vazia, não apaga o que já tínhamos
    antigo = json.load(open(SAIDA)) if os.path.exists(SAIDA) else None
    if antigo:
        for k, v in antigo.get('classificacao', {}).items():
            novo = dados['classificacao'].get(k)
            if novo is None or (not any(novo.get(x) for x in ('pilotos', 'hypercar_pilotos')) and any(v.get(x) for x in ('pilotos', 'hypercar_pilotos'))):
                dados['classificacao'][k] = v
        for k, v in antigo.get('resultados', {}).items():
            dados['resultados'].setdefault(k, v)
        corpo = json.dumps(dados, ensure_ascii=False, sort_keys=True); h = hashlib.sha256(corpo.encode()).hexdigest()
    if h != est.get('hash'):
        dados['atualizadoEm'] = agora
        os.makedirs(os.path.dirname(SAIDA), exist_ok=True)
        for p in (x for x in (SAIDA, BASE_APP) if x):
            tmp = p + '.tmp'
            json.dump(dados, open(tmp, 'w'), ensure_ascii=False)
            os.replace(tmp, p)
        est['hash'] = h
        log('dados novos publicados', 'fim de semana' if fds else '')
    else:
        log('sem novidades')
    json.dump(est, open(ESTADO, 'w'))
    # agenda do iPhone (.ics por categoria), ao lado do dados.json publicado no site
    try:
        import agenda
        aqui = os.path.dirname(os.path.abspath(__file__))
        docs = os.path.dirname(os.path.dirname(SAIDA))  # .../docs/dados/dados.json -> .../docs
        if os.path.basename(docs) == 'docs' and os.path.exists(SAIDA):
            n = agenda.gerar(SAIDA, docs, os.path.join(aqui, 'circuitos.json'), os.path.join(aqui, 'nomes-en.json'))
            if n: log('agenda atualizada:', n, 'arquivos')
    except Exception as e:
        log('agenda: erro', e)


if __name__ == '__main__':
    main()
