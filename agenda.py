#!/usr/bin/env python3
"""Agenda do iPhone: um calendário assinável (.ics) por categoria, em português e inglês.

Lê o dados.json (calendários com horários oficiais) e grava docs/agenda/{pt,en}/{f1,wec,24h}.ics.
O app abre webcal://trackbaseapp.com/agenda/pt/f1.ics e o iPhone assina; quando um horário muda aqui,
a agenda da pessoa se atualiza sozinha. Só reescreve o arquivo se o conteúdo mudou (sem commits à toa).

Uso: python3 agenda.py <dados.json> <pasta docs> [circuitos.json] [nomes-en.json]
"""
import json, os, re, sys
from datetime import date, datetime, timedelta

SERIES = {
    'f1': ('f1_', 'F1', {'pt': 'TrackBase · Fórmula 1', 'en': 'TrackBase · Formula 1'}, '#E10600'),
    'wec': ('wec_', 'WEC', {'pt': 'TrackBase · WEC', 'en': 'TrackBase · WEC'}, '#1E90FF'),
    'imsa': ('imsa_', 'IMSA', {'pt': 'TrackBase · IMSA', 'en': 'TrackBase · IMSA'}, '#17A34A'),
    '24h': ('h24_', '24H', {'pt': 'TrackBase · 24 Horas', 'en': 'TrackBase · 24 Hours'}, '#F5B700'),
    'motogp': ('motogp_', 'MotoGP', {'pt': 'TrackBase · MotoGP', 'en': 'TrackBase · MotoGP'}, '#FF5A1F'),
    'moto2': ('moto2_', 'MOTO2', {'pt': 'TrackBase · Moto2', 'en': 'TrackBase · Moto2'}, '#8B5CF6'),
    'moto3': ('moto3_', 'MOTO3', {'pt': 'TrackBase · Moto3', 'en': 'TrackBase · Moto3'}, '#EC4899'),
    'stock': ('stock_', 'Stock', {'pt': 'TrackBase · Stock Car', 'en': 'TrackBase · Stock Car'}, '#8B5CF6'),
    'nascar': ('nascar_', 'NASCAR', {'pt': 'TrackBase · NASCAR', 'en': 'TrackBase · NASCAR'}, '#E11D74'),
    'nascarbr': ('nascarbr_', 'NASCARBR', {'pt': 'TrackBase · NASCAR Brasil', 'en': 'TrackBase · NASCAR Brasil'}, '#14B8A6'),
    'indy': ('indy_', 'INDY', {'pt': 'TrackBase · IndyCar', 'en': 'TrackBase · IndyCar'}, '#4361EE'),
    'gtwc': ('gtwc_', 'GTWC', {'pt': 'TrackBase · GT World Challenge', 'en': 'TrackBase · GT World Challenge'}, '#84CC16'),
    'dtm': ('dtm_', 'DTM', {'pt': 'TrackBase · DTM', 'en': 'TrackBase · DTM'}, '#FACC15'),
    'elms': ('elms_', 'ELMS', {'pt': 'TrackBase · ELMS', 'en': 'TrackBase · ELMS'}, '#E2725B'),
    'supergt': ('supergt_', 'Super GT', {'pt': 'TrackBase · Super GT', 'en': 'TrackBase · Super GT'}, '#C8102E'),
    'supercars': ('supercars_', 'SUPERCARS', {'pt': 'TrackBase · Supercars', 'en': 'TrackBase · Supercars'}, '#F43F5E'),
    'copatruck': ('copatruck_', 'TRUCK', {'pt': 'TrackBase · Copa Truck', 'en': 'TrackBase · Copa Truck'}, '#EA580C'),
    'formulatruck': ('formulatruck_', 'FTRUCK', {'pt': 'TrackBase · Fórmula Truck', 'en': 'TrackBase · Fórmula Truck'}, '#0F766E'),
    'turismonacional': ('turismonacional_', 'TN', {'pt': 'TrackBase · Turismo Nacional', 'en': 'TrackBase · Turismo Nacional'}, '#7C3AED'),
    'f4brasil': ('f4brasil_', 'F4BR', {'pt': 'TrackBase · Fórmula 4 Brasil', 'en': 'TrackBase · Fórmula 4 Brasil'}, '#0891B2'),
    'supercup': ('supercup_', 'SUPERCUP', {'pt': 'TrackBase · Porsche Supercup', 'en': 'TrackBase · Porsche Supercup'}, '#B9BEC7'),
    'f2': ('f2_', 'F2', {'pt': 'TrackBase · Fórmula 2', 'en': 'TrackBase · Formula 2'}, '#0284C7'),
    'f3': ('f3_', 'F3', {'pt': 'TrackBase · Fórmula 3', 'en': 'TrackBase · Formula 3'}, '#D97706'),
    'pcb': ('pcb_', 'PCB', {'pt': 'TrackBase · Porsche Cup Brasil', 'en': 'TrackBase · Porsche Cup Brasil'}, '#C026D3'),
    'wrc': ('wrc_', 'WRC', {'pt': 'TrackBase · WRC', 'en': 'TrackBase · WRC'}, '#C026D3'),
    'fe': ('fe_', 'FE', {'pt': 'TrackBase · Fórmula E', 'en': 'TrackBase · Formula E'}, '#00C2FF'),
}
SESSOES_EN = {'TL1': 'FP1', 'TL2': 'FP2', 'TL3': 'FP3', 'Classificação': 'Qualifying', 'Classificação Sprint': 'Sprint Qualifying',
              'Classificação da Sprint': 'Sprint Qualifying', 'Sprint': 'Sprint', 'Corrida': 'Race'}
DURACAO_MIN = {'TL1': 60, 'TL2': 60, 'TL3': 60, 'Classificação': 60, 'Classificação Sprint': 45, 'Classificação da Sprint': 45, 'Sprint': 60, 'Corrida': 120}


def esc(s):
    return str(s).replace('\\', '\\\\').replace(';', '\\;').replace(',', '\\,').replace('\n', '\\n')


def dobra(linha):
    # RFC 5545: linhas de até 75 bytes, continuação começa com espaço
    b = linha.encode()
    if len(b) <= 75:
        return linha
    partes, atual = [], b''
    for ch in linha:
        c = ch.encode()
        if len(atual) + len(c) > (75 if not partes else 74):
            partes.append(atual.decode()); atual = b''
        atual += c
    partes.append(atual.decode())
    return '\r\n '.join(partes)


def utc(iso):
    return datetime.fromisoformat(iso.replace('Z', '+00:00')).strftime('%Y%m%dT%H%M%SZ')


def duracao_min(e):
    """duração em minutos: campo 'duracao' (IMSA: "6 h", "2h40", "1h40") ou o nome da prova."""
    m = re.match(r'^\s*(\d+)\s*h\s*(\d+)?', e.get('duracao') or '')
    if m:
        return int(m.group(1)) * 60 + int(m.group(2) or 0)
    return horas_do_evento(e.get('evento')) * 60


def horas_do_evento(nome):
    m = re.search(r'(\d+)\s*(Horas|Hours)', nome or '')
    if m:
        return int(m.group(1))
    if re.search(r'1812', nome or ''):
        return 10
    k = re.search(r'(\d+)\s*km', nome or '')
    if k:  # Super GT: 250/300 km ~2 h; 1000 km de Suzuka ~6 h
        return max(2, round(int(k.group(1)) / 170))
    if re.search(r'km', nome or ''):
        return 10
    return 6


RALI_EN = {'Rali de Monte Carlo': 'Rallye Monte-Carlo', 'Rali da Suécia': 'Rally Sweden', 'Safari Rally Quênia': 'Safari Rally Kenya', 'Rali da Croácia': 'Croatia Rally',
           'Rali das Ilhas Canárias': 'Rally Islas Canarias', 'Rali de Portugal': 'Rally de Portugal', 'Rali do Japão': 'Rally Japan', 'Rali Acrópole': 'Acropolis Rally',
           'Rali da Estônia': 'Rally Estonia', 'Rali da Finlândia': 'Rally Finland', 'Rali do Paraguai': 'Rally del Paraguay', 'Rali do Chile': 'Rally Chile',
           'Rali da Sardenha': 'Rally Italia Sardegna', "Rali d'Italia": "Rally d'Italia", 'Rali dos Estados Unidos': 'Rally USA', 'Rali da Escócia': 'Rally Scotland',
           'Rali da Arábia Saudita': 'Rally Saudi Arabia'}


def nome_en(serie, e, en):
    if serie == 'WRC':
        return RALI_EN.get(e.get('evento', ''), e.get('evento', ''))
    if serie in ('F1', 'MotoGP', 'MOTO2', 'MOTO3'):
        gp = e.get('gp', '')
        return en.get('GP:' + gp) or f"{en.get(gp, gp)} GP"
    ev = e.get('evento', '')
    if ev in en:
        return en[ev]
    m = re.match(r'^(\d+) Horas d[eao] (.+)$', ev)
    if m:
        return f"{m.group(1)} Hours of {en.get(m.group(2), m.group(2))}"
    k = re.match(r'^(\d+) km d[eao] (.+?)( \(final\))?$', ev)
    if k:
        return f"{k.group(2)} {k.group(1)} km" + (' (finale)' if k.group(3) else '')
    g = re.match(r'^GP de (.+)$', ev)
    return f"{g.group(1)} Grand Prix" if g else ev


def eventos(cal, chave, serie, lang, circ, en):
    out = []
    for k in sorted(x for x in cal if x.startswith(chave)):
        ano = k.split('_')[1]
        for e in cal[k].get('etapas', []):
            nome = (f"GP {'das Américas' if e.get('gp') == 'Américas' else e.get('gp')}" if serie in ('F1', 'MotoGP', 'MOTO2', 'MOTO3') else e.get('evento', '')) if lang == 'pt' else nome_en(serie, e, en)
            lugar = circ.get(e.get('circuito'), '')
            uid0 = f"{serie}-{ano}-{e.get('r')}"
            nota = 'Abra o TrackBase para a ficha do circuito.' if lang == 'pt' else 'Open TrackBase for the circuit guide.'
            if serie == 'F1':
                # sessões vêm com 'tipo' (coletor de horários); 'nome' é o rótulo da agenda
                NOME = {'quali': 'Classificação', 'sprintquali': 'Classificação Sprint', 'sprint': 'Sprint', 'corrida': 'Corrida'}
                sess = [dict(s, nome=s.get('nome') or (f"TL{s.get('n', 1)}" if s.get('tipo') == 'tl' else NOME.get(s.get('tipo'), s.get('tipo', '').capitalize())))
                        for s in e.get('sessoes', []) if s.get('hora')]
                if e.get('hora') and not any(s['nome'] == 'Corrida' for s in sess):
                    sess.append({'nome': 'Corrida', 'hora': e['hora']})
                if sess:
                    for s in sess:
                        rot = s['nome'] if lang == 'pt' else SESSOES_EN.get(s['nome'], s['nome'])
                        ini = s['hora']
                        fim = (datetime.fromisoformat(ini.replace('Z', '+00:00')) + timedelta(minutes=DURACAO_MIN.get(s['nome'], 60))).isoformat()
                        out.append(dict(uid=f"{uid0}-{re.sub(r'[^a-z0-9]', '', s['nome'].lower())}", titulo=f"{nome} · {rot}" if s['nome'] != 'Corrida' else f"🏁 {nome}",
                                        ini=utc(ini), fim=utc(fim), lugar=lugar, nota=nota, alarme=s['nome'] == 'Corrida'))
                    continue
            elif e.get('hora'):
                ini = e['hora']
                fim = (datetime.fromisoformat(ini.replace('Z', '+00:00')) + timedelta(minutes=duracao_min(e))).isoformat()
                out.append(dict(uid=uid0, titulo=f"🏁 {nome}", ini=utc(ini), fim=utc(fim), lugar=lugar, nota=nota, alarme=True))
                continue
            d = date.fromisoformat(e['data'])
            if serie == 'WRC':
                # rali: quinta a domingo, dia inteiro (a data guardada é o domingo)
                out.append(dict(uid=uid0, titulo=f"🏁 {nome}", dia0=(d - timedelta(days=3)).strftime('%Y%m%d'), dia1=(d + timedelta(days=1)).strftime('%Y%m%d'),
                                lugar=lugar, nota=nota, alarme=False))
                continue
            # sem horário divulgado: evento de dia inteiro (24 h ocupam a véspera e o dia)
            d0 = d - timedelta(days=1) if (serie == '24H' or duracao_min(e) >= 24 * 60) else d
            falta = ' (horário a confirmar)' if lang == 'pt' else ' (start time TBC)'
            out.append(dict(uid=uid0, titulo=f"🏁 {nome}{falta}", dia0=d0.strftime('%Y%m%d'), dia1=(d + timedelta(days=1)).strftime('%Y%m%d'),
                            lugar=lugar, nota=nota, alarme=False))
    return out


def ics(nome_cal, cor, evs):
    L = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//TrackBase//Agenda//PT', 'CALSCALE:GREGORIAN', 'METHOD:PUBLISH',
         f'X-WR-CALNAME:{esc(nome_cal)}', 'X-WR-TIMEZONE:UTC', f'X-APPLE-CALENDAR-COLOR:{cor}',
         'REFRESH-INTERVAL;VALUE=DURATION:PT6H', 'X-PUBLISHED-TTL:PT6H']
    for e in evs:
        L += ['BEGIN:VEVENT', f"UID:{e['uid']}@trackbaseapp.com", 'DTSTAMP:20261220T000000Z']
        if 'dia0' in e:
            L += [f"DTSTART;VALUE=DATE:{e['dia0']}", f"DTEND;VALUE=DATE:{e['dia1']}", 'TRANSP:TRANSPARENT']
        else:
            L += [f"DTSTART:{e['ini']}", f"DTEND:{e['fim']}"]
        L += [f"SUMMARY:{esc(e['titulo'])}"]
        if e['lugar']:
            L.append(f"LOCATION:{esc(e['lugar'])}")
        L += [f"DESCRIPTION:{esc(e['nota'])}", 'URL:https://trackbaseapp.com']
        if e.get('alarme'):
            L += ['BEGIN:VALARM', 'ACTION:DISPLAY', f"DESCRIPTION:{esc(e['titulo'])}", 'TRIGGER:-PT1H', 'END:VALARM']
        L.append('END:VEVENT')
    L.append('END:VCALENDAR')
    return '\r\n'.join(dobra(x) for x in L) + '\r\n'


def gerar(dados_path, docs, circ_path=None, en_path=None):
    cal = json.load(open(dados_path))['calendarios']
    circ = json.load(open(circ_path)) if circ_path and os.path.exists(circ_path) else {}
    en = json.load(open(en_path)) if en_path and os.path.exists(en_path) else {}
    mudou = 0
    for lang in ('pt', 'en'):
        pasta = os.path.join(docs, 'agenda', lang)
        os.makedirs(pasta, exist_ok=True)
        for arq, (chave, serie, nomes, cor) in SERIES.items():
            txt = ics(nomes[lang], cor, eventos(cal, chave, serie, lang, circ, en))
            p = os.path.join(pasta, f'{arq}.ics')
            if not os.path.exists(p) or open(p, encoding='utf-8', newline='').read() != txt:
                with open(p, 'w', encoding='utf-8', newline='') as f:
                    f.write(txt)
                mudou += 1
    return mudou


if __name__ == '__main__':
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    print('agenda: arquivos atualizados =', gerar(*sys.argv[1:5]))
