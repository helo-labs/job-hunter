# job-hunter

Scraper diário de vagas remotas no Brasil (IA, LLM, automação, Node.js/Python júnior) usando [python-jobspy](https://github.com/speedyapply/JobSpy). Roda todo dia às 9h (Brasília) no GitHub Actions e mantém um histórico em CSV.

- Sites: LinkedIn, Indeed, Glassdoor e Google Jobs (se um falhar, os outros seguem).
- Só vagas remotas publicadas nas últimas 72h.
- Pré-filtro: descarta títulos sênior/lead/gerente etc., descarta a Zenvia e remove duplicadas.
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
