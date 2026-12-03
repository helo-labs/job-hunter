"""Scraper diário de vagas remotas (Brasil) usando python-jobspy.

Atualiza data/historico.csv e grava data/ultima_execucao.csv.
"""

from __future__ import annotations

import logging
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests
import yaml
from jobspy import scrape_jobs

BASE = Path(__file__).resolve().parent
CONFIG = BASE / "config.yaml"
DATA = BASE / "data"
HISTORICO = DATA / "historico.csv"
ULTIMA = DATA / "ultima_execucao.csv"

COLUNAS = [
    "data_coleta", "primeira_vez", "site", "titulo", "empresa", "local", "remoto",
    "nivel_detectado", "salario_min", "salario_max", "moeda", "intervalo_salario",
    "data_publicacao", "link", "descricao_curta",
]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("job-hunter")


def normalizar(texto) -> str:
    """minúsculas, sem acento, só letras/números separados por espaço."""
    if texto is None or (isinstance(texto, float) and pd.isna(texto)):
        return ""
    texto = unicodedata.normalize("NFKD", str(texto)).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", " ", texto.lower()).strip()


def detectar_nivel(titulo, job_level) -> str:
    t = normalizar(titulo)
    nivel = normalizar(job_level)
    if re.search(r"\b(internship|intern|apprentice|trainee)\b", nivel) and not re.search(r"\b(junior|jr|pleno)\b", t):
        return "estágio"
    if re.search(r"\b(estagio|estagiario|estagiaria|intern|internship|trainee)\b", t):
        return "estágio"
    if re.search(r"\b(junior|jr|entry level)\b", t):
        return "júnior"
    if re.search(r"\b(pleno|pl|mid level|mid)\b", t):
        return "pleno"
    if nivel:
        return nivel
    return "não informado"


# ---------------------------------------------------------------- coleta

GUPY_URL = "https://portal.gupy.io/api/job-search/jobs"
GUPY_NIVEL = {
    "vacancy_type_internship": "internship",
    "vacancy_type_apprentice": "apprentice",
    "vacancy_type_trainee": "trainee",
}


def coletar_gupy(termo: str, cfg: dict) -> pd.DataFrame:
    """Busca na API pública do portal da Gupy (só remotas, últimas `hours_old` horas)."""
    limite = datetime.now(timezone.utc) - timedelta(hours=cfg.get("hours_old", 72))
    maximo = cfg.get("results_wanted", 30)
    linhas, offset, por_pagina = [], 0, 50
    while len(linhas) < maximo:
        params = {"jobName": termo, "limit": por_pagina, "offset": offset}
        if cfg.get("is_remote", True):
            params["workplaceType"] = "remote"
        r = requests.get(GUPY_URL, params=params, timeout=30,
                         headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
        r.raise_for_status()
        dados = r.json().get("data") or []
        for j in dados:
            pub = pd.to_datetime(j.get("publishedDate"), utc=True, errors="coerce")
            if pd.isna(pub) or pub < limite:
                continue
            local = ", ".join(x for x in (j.get("city"), j.get("state")) if x) or "Brasil"
            if j.get("workplaceType") == "remote":
                local = f"Remoto ({local})" if local != "Brasil" else "Remoto, Brasil"
            linhas.append({
                "site": "gupy",
                "title": j.get("name"),
                "company": j.get("careerPageName"),
                "location": local,
                "is_remote": j.get("workplaceType") == "remote",
                "job_level": GUPY_NIVEL.get(j.get("type")),
                "date_posted": pub.date(),
                "job_url": j.get("jobUrl"),
                "description": j.get("description"),
            })
        if len(dados) < por_pagina:
            break
        offset += por_pagina
    return pd.DataFrame(linhas[:maximo])


def coletar_jobspy(site: str, termo: str, cfg: dict) -> pd.DataFrame:
    kwargs = dict(
        site_name=[site],
        search_term=termo,
        location=cfg.get("location", "Brazil"),
        is_remote=cfg.get("is_remote", True),
        hours_old=cfg.get("hours_old", 72),
        country_indeed=cfg.get("country_indeed", "Brazil"),
        results_wanted=cfg.get("results_wanted", 30),
        verbose=0,
    )
    if site == "linkedin" and cfg.get("linkedin_fetch_description", True):
        # equivale ao linkedin_fetch_description=True (nome antigo, depreciado no jobspy 1.5)
        kwargs["fetch_description"] = True
    if site == "google":
        kwargs["google_search_term"] = cfg["google_template"].format(termo=termo)
    tentativas = cfg.get("retry_429_tentativas", 2)
    for tentativa in range(tentativas + 1):
        df = scrape_jobs(**kwargs)
        erros = (df.attrs or {}).get("errors") or {}
        if df.empty and any("429" in str(e) for e in erros.values()) and tentativa < tentativas:
            espera = cfg.get("retry_429_espera", 30) * (tentativa + 1)
            log.warning("[%s] '%s': 429, tentando de novo em %ds", site, termo, espera)
            time.sleep(espera)
            continue
        for s, err in erros.items():
            log.error("[%s] '%s' falhou: %s", s, termo, err)
        return df
    return df


def coletar(cfg: dict) -> pd.DataFrame:
    frames = []
    termos = cfg["termos"]
    for i, termo in enumerate(termos):
        for site in cfg["sites"]:
            try:  # um site com erro não derruba a execução
                if site == "gupy":
                    df = coletar_gupy(termo, cfg)
                else:
                    df = coletar_jobspy(site, termo, cfg)
            except Exception as e:
                log.error("[%s] '%s' falhou: %s", site, termo, e)
                continue
            log.info("[%s] '%s': %d vagas", site, termo, len(df))
            if not df.empty:
                frames.append(df)
        if i < len(termos) - 1:
            time.sleep(cfg.get("pausa_entre_termos", 5))
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


# ---------------------------------------------------------------- filtro

def converter(df: pd.DataFrame, hoje: str) -> pd.DataFrame:
    def col(nome):
        return df[nome] if nome in df.columns else pd.Series([None] * len(df))

    out = pd.DataFrame({
        "data_coleta": hoje,
        "primeira_vez": hoje,
        "site": col("site"),
        "titulo": col("title"),
        "empresa": col("company"),
        "local": col("location"),
        "remoto": col("is_remote"),
        "nivel_detectado": [detectar_nivel(t, l) for t, l in zip(col("title"), col("job_level"))],
        "salario_min": col("min_amount"),
        "salario_max": col("max_amount"),
        "moeda": col("currency"),
        "intervalo_salario": col("interval"),
        "data_publicacao": col("date_posted"),
        "link": col("job_url"),
        "descricao_curta": col("description").fillna("").astype(str).str.slice(0, 500),
    })
    return out[COLUNAS]


def chave(df: pd.DataFrame) -> pd.Series:
    return df["empresa"].map(normalizar) + "|" + df["titulo"].map(normalizar)


def padrao_palavras(lista) -> re.Pattern:
    """Regex que casa qualquer termo da lista como palavra/frase inteira (sem acento)."""
    termos = [re.escape(normalizar(t)) for t in lista if normalizar(t)]
    return re.compile(r"\b(?:" + "|".join(termos) + r")\b") if termos else re.compile(r"(?!)")


def prefiltrar(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    if df.empty:
        return df
    n0 = len(df)
    titulos = df["titulo"].map(normalizar)
    df = df[~titulos.str.contains(padrao_palavras(cfg["titulos_excluidos"]))]

    # só tech: precisa ter algum termo tech e nenhum termo de área não-tech
    titulos = df["titulo"].map(normalizar)
    eh_tech = titulos.str.contains(padrao_palavras(cfg.get("termos_tech", [])))
    nao_tech = titulos.str.contains(padrao_palavras(cfg.get("termos_nao_tech", [])))
    n1 = len(df)
    df = df[eh_tech & ~nao_tech]
    log.info("Filtro tech: %d -> %d vagas", n1, len(df))

    # remoto: o local diz remoto, ou o título diz remoto
    remoto = padrao_palavras(cfg.get("termos_remoto", []))
    local_remoto = df["local"].map(normalizar).str.contains(remoto)
    titulo_remoto = df["titulo"].map(normalizar).str.contains(remoto)
    n1 = len(df)
    df = df[local_remoto | titulo_remoto]
    log.info("Filtro remoto: %d -> %d vagas", n1, len(df))

    empresas = df["empresa"].map(normalizar)
    for emp in cfg.get("empresas_excluidas", []):
        df = df[~empresas.loc[df.index].str.contains(normalizar(emp), regex=False)]

    df = df[df["link"].notna() & (df["link"].astype(str) != "")]
    df = df.drop_duplicates(subset="link")
    df = df.loc[~chave(df).duplicated()]
    log.info("Pré-filtro: %d -> %d vagas", n0, len(df))
    return df.reset_index(drop=True)


# ---------------------------------------------------------------- histórico

def atualizar_historico(novas: pd.DataFrame, hoje: str) -> pd.DataFrame:
    if HISTORICO.exists():
        hist = pd.read_csv(HISTORICO, dtype=str, keep_default_na=False)
        hist = hist.reindex(columns=COLUNAS, fill_value="")
    else:
        hist = pd.DataFrame(columns=COLUNAS)

    if novas.empty:
        return hist

    pos_link = {l: i for i, l in enumerate(hist["link"]) if l}
    pos_chave = {c: i for i, c in enumerate(chave(hist)) if c != "|"}

    novas = novas.copy()
    novas_chave = chave(novas)
    linhas_novas = []
    for idx, row in novas.iterrows():
        i = pos_link.get(row["link"])
        if i is None:
            i = pos_chave.get(novas_chave[idx])
        if i is not None:
            hist.iat[i, hist.columns.get_loc("data_coleta")] = hoje
            novas.at[idx, "primeira_vez"] = hist.iat[i, hist.columns.get_loc("primeira_vez")]
        else:
            linhas_novas.append(row)

    if linhas_novas:
        hist = pd.concat([hist, pd.DataFrame(linhas_novas)[COLUNAS]], ignore_index=True)
    log.info("Histórico: %d vagas novas, %d já conhecidas", len(linhas_novas), len(novas) - len(linhas_novas))
    # devolve as novas com primeira_vez corrigida via atributo
    hist.attrs["dia"] = novas
    return hist


def main() -> int:
    cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
    hoje = datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%Y-%m-%d")
    DATA.mkdir(exist_ok=True)

    bruto = coletar(cfg)
    log.info("Coletadas %d vagas no total", len(bruto))
    dia = prefiltrar(converter(bruto, hoje), cfg) if not bruto.empty else pd.DataFrame(columns=COLUNAS)

    hist = atualizar_historico(dia, hoje)
    dia = hist.attrs.pop("dia", dia)

    dia.to_csv(ULTIMA, index=False)
    hist.to_csv(HISTORICO, index=False)
    log.info("Salvo: %s (%d linhas), %s (%d linhas)", ULTIMA.name, len(dia), HISTORICO.name, len(hist))
    return 0


if __name__ == "__main__":
    sys.exit(main())
