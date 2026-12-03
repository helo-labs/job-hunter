"""Scraper diário de vagas remotas (Brasil) usando python-jobspy.

Atualiza data/historico.csv e grava data/ultima_execucao.csv.
"""

from __future__ import annotations

import logging
import re
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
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
    if re.search(r"\b(estagio|estagiario|estagiaria|intern|internship|trainee)\b", t):
        return "estágio"
    if re.search(r"\b(junior|jr|entry level)\b", t):
        return "júnior"
    if re.search(r"\b(pleno|pl|mid level|mid)\b", t):
        return "pleno"
    nivel = normalizar(job_level)
    if nivel:
        return nivel
    return "não informado"


# ---------------------------------------------------------------- coleta

def coletar(cfg: dict) -> pd.DataFrame:
    frames = []
    termos = cfg["termos"]
    for i, termo in enumerate(termos):
        for site in cfg["sites"]:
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
            if site == "google":
                kwargs["google_search_term"] = cfg["google_template"].format(termo=termo)
            try:
                df = scrape_jobs(**kwargs)
            except Exception as e:  # um site com erro não derruba a execução
                log.error("[%s] '%s' falhou: %s", site, termo, e)
                continue
            erros = (df.attrs or {}).get("errors") or {}
            for s, err in erros.items():
                log.error("[%s] '%s' falhou: %s", s, termo, err)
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


def prefiltrar(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    if df.empty:
        return df
    n0 = len(df)
    termos = [re.escape(normalizar(t)) for t in cfg["titulos_excluidos"]]
    padrao = re.compile(r"\b(" + "|".join(termos) + r")\b")
    titulos = df["titulo"].map(normalizar)
    df = df[~titulos.str.contains(padrao)]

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
