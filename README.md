# job-hunter

Scraper diário de vagas remotas no Brasil (IA, LLM, automação, Node.js/Python júnior) usando [python-jobspy](https://github.com/speedyapply/JobSpy). Roda todo dia às 9h (Brasília) no GitHub Actions e mantém um histórico em CSV.

- Sites: LinkedIn, Indeed e Glassdoor (via python-jobspy) e Gupy (API pública do portal.gupy.io). Se um falhar, os outros seguem; 429 do LinkedIn tem retry automático.
- Google Jobs está desativado no `config.yaml`: o Google passou a exigir JavaScript e o jobspy não recebe vagas.
- Glassdoor costuma ser bloqueado (403) nos servidores do GitHub Actions; rodando local funciona.
- Só vagas remotas publicadas nas últimas 72h.
- Pré-filtro: descarta títulos sênior/lead/gerente etc., títulos que não são de tech, vagas cujo local e título não dizem remoto, a Zenvia e duplicadas (listas de termos no `config.yaml`).
- LinkedIn com descrição completa (`linkedin_fetch_description` no `config.yaml`).
- `data/historico.csv`: todas as vagas já vistas (`primeira_vez` = dia em que apareceu pela primeira vez).
- `data/ultima_execucao.csv`: só o resultado da última execução.

Termos de busca, sites e filtros ficam em `config.yaml`.

## Rodar local

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python scraper.py
```

## GitHub Actions

O workflow `.github/workflows/scrape.yml` roda no cron `0 12 * * *` e também manualmente (`gh workflow run scrape.yml`). Ele só faz commit se os CSVs mudarem.
