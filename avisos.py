#!/usr/bin/env python3
"""Abre e fecha avisos (Issues) no GitHub a partir de pendencias.json, gerado pelo atualiza.py.

- Pendência nova: abre um aviso atribuído ao dono do projeto (o GitHub manda e-mail).
- Pendência resolvida (o dado chegou ao calendário): fecha o aviso sozinho.
Roda no GitHub Actions, com o gh já instalado e GH_TOKEN do próprio workflow.
"""
import json, os, subprocess, sys

ROTULO = 'pendencia-dados'
DONO = os.environ.get('TRACKBASE_DONO', '')


def gh(*a, ok=False):
    r = subprocess.run(['gh', *a], capture_output=True, text=True)
    if r.returncode and not ok:
        print('gh falhou:', ' '.join(a[:3]), r.stderr.strip(), flush=True)
    return r.stdout


def main(caminho):
    pend = json.load(open(caminho))
    gh('label', 'create', ROTULO, '--color', 'FBCA04', '--description', 'Dado que falta no calendário do app', ok=True)
    abertos = json.loads(gh('issue', 'list', '--label', ROTULO, '--state', 'open', '--json', 'number,title', '--limit', '200') or '[]')
    titulos = {i['title']: i['number'] for i in abertos}
    querem = {p['titulo'] for p in pend}
    for p in pend:
        if p['titulo'] in titulos:
            continue
        corpo = (p['texto'] + '\n\nPara resolver: peça ao Claude "atualize os horários/vencedores do TrackBase". '
                 'Este aviso fecha sozinho quando o dado entrar no calendário.')
        args = ['issue', 'create', '--title', p['titulo'], '--body', corpo, '--label', ROTULO]
        if DONO:
            args += ['--assignee', DONO]
        gh(*args)
        print('aberto:', p['titulo'], flush=True)
    for t, n in titulos.items():
        if t not in querem:
            gh('issue', 'close', str(n), '--comment', 'Resolvido: o dado já está no calendário do app.')
            print('fechado:', t, flush=True)


if __name__ == '__main__':
    if len(sys.argv) > 1 and os.path.exists(sys.argv[1]):
        main(sys.argv[1])
