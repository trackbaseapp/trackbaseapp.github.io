# TrackBase — dados e páginas públicas

Site: GitHub Pages servindo a pasta `docs/`.

- `docs/dados/dados.json`: o que o app baixa (resultados, classificações, calendário, grids das 24 Horas).
- `docs/privacidade.html`: política de privacidade (link na App Store e no app).
- `docs/index.html`: página de suporte.

A tarefa `Atualizar dados` (GitHub Actions) roda a cada 10 minutos. O `atualiza.py` decide se trabalha:
a cada 5 min em fim de semana de corrida e a cada 6 h no resto. Fontes: Jolpica F1 e Wikipédia (CC BY-SA 4.0).
`docs/dados/verificado.txt` muda uma vez por dia e mantém a tarefa ativa.

Calendário e grids são editados no projeto do app e copiados para cá por `servidor/publicar_site.sh`.
