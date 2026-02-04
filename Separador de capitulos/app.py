import io
import re
import zipfile
from dataclasses import dataclass
from typing import List, Tuple

import pandas as pd
import streamlit as st
from pypdf import PdfReader, PdfWriter


# ============================================================
# Helpers / Utils
# ============================================================

def sanitize_filename(name: str, max_len: int = 120) -> str:
    """Sanitiza nome para Windows (remove caracteres inválidos e limita tamanho)."""
    name = (name or "").strip()
    name = re.sub(r'[\\/:*?"<>|]+', " - ", name)
    name = re.sub(r"\s+", " ", name).strip()
    if not name:
        name = "capitulo"
    return name[:max_len].strip()


def normalize_spaces(text: str) -> str:
    return re.sub(r"[ \t]+", " ", (text or "").replace("\u00a0", " ")).strip()


def safe_int(x, default=None):
    try:
        return int(x)
    except Exception:
        return default


# ============================================================
# Models
# ============================================================

@dataclass
class TocEntry:
    title: str
    start_page_1based: int


# ============================================================
# PDF functions
# ============================================================

def load_pdf(file_bytes: bytes) -> PdfReader:
    return PdfReader(io.BytesIO(file_bytes))


def extract_page_text(reader: PdfReader, page_index_0based: int) -> str:
    try:
        txt = reader.pages[page_index_0based].extract_text() or ""
        return txt
    except Exception:
        return ""


def find_index_pages(reader: PdfReader, keyword: str, max_pages_scan: int) -> List[int]:
    """
    Procura páginas iniciais que contenham o texto do índice (ex: "Índice Geral").
    """
    hits = []
    limit = min(len(reader.pages), max_pages_scan)
    key = (keyword or "").strip().lower()
    if not key:
        return hits

    for i in range(limit):
        txt = extract_page_text(reader, i)
        if key in (txt or "").lower():
            hits.append(i)
    return hits


# ============================================================
# TOC parsing
# ============================================================

def parse_toc_from_text(text: str) -> List[TocEntry]:
    """
    Parse de linhas do índice que terminam em número (página).

    Exemplos comuns:
      "CAPÍTULO 1 — Título .......... 12"
      "Capítulo 2 - Algo ...... 35"
      "1. Introdução .... 5"

    Regra: linha que termina em 1-4 dígitos, geralmente após espaços/pontilhados.
    """
    entries: List[TocEntry] = []
    if not text:
        return entries

    lines = [normalize_spaces(l) for l in text.splitlines()]
    lines = [l for l in lines if l]

    end_page_re = re.compile(r"(.*?)(?:\.{2,}|\s)\s*(\d{1,4})\s*$")

    for line in lines:
        m = end_page_re.match(line)
        if not m:
            continue

        raw_title = (m.group(1) or "").strip(" .-–—\t")
        page_str = (m.group(2) or "").strip()

        # descarta título curto demais / ruídos
        if len(raw_title) < 3:
            continue
        if raw_title.lower() in ["índice geral", "indice geral"]:
            continue

        page_1 = safe_int(page_str, default=None)
        if not page_1 or page_1 <= 0:
            continue

        entries.append(TocEntry(title=raw_title, start_page_1based=page_1))

    # dedup + ordenar
    dedup = {}
    for e in entries:
        dedup[(e.title.lower(), e.start_page_1based)] = e
    out = list(dedup.values())
    out.sort(key=lambda x: x.start_page_1based)
    return out


def parse_toc_from_reader(reader: PdfReader, index_page0: int, extra_after: int) -> List[TocEntry]:
    """
    Junta texto da página do índice + N páginas seguintes (caso o índice continue).
    """
    start = index_page0
    end = min(len(reader.pages), start + 1 + max(0, extra_after))
    merged = []
    for i in range(start, end):
        merged.append(extract_page_text(reader, i))
    return parse_toc_from_text("\n".join(merged))


# ============================================================
# Split logic
# ============================================================

def build_ranges(
    entries: List[TocEntry],
    total_pages: int,
    page_offset: int = 0,
) -> List[Tuple[TocEntry, int, int]]:
    """
    Constrói intervalos (start0, end0 inclusive) para cada capítulo.

    page_offset:
      - se o índice usa numeração "impressa" diferente da posição real no PDF,
        você pode ajustar aqui.
      - Ex: se a página 1 do índice corresponde à página 7 do PDF, offset = +6
        (start0 = (start_page + offset) - 1)
    """
    cleaned = []
    for e in entries:
        p = e.start_page_1based + page_offset
        if 1 <= p <= total_pages:
            cleaned.append(TocEntry(title=e.title, start_page_1based=p))

    cleaned.sort(key=lambda x: x.start_page_1based)
    if not cleaned:
        return []

    ranges = []
    for i, e in enumerate(cleaned):
        start0 = e.start_page_1based - 1
        if i < len(cleaned) - 1:
            next_start0 = cleaned[i + 1].start_page_1based - 1
            end0 = max(start0, next_start0 - 1)
        else:
            end0 = total_pages - 1
        ranges.append((e, start0, end0))
    return ranges


def split_pdf(reader: PdfReader, start0: int, end0: int) -> bytes:
    writer = PdfWriter()
    for i in range(start0, end0 + 1):
        writer.add_page(reader.pages[i])
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def make_zip(reader: PdfReader, ranges: List[Tuple[TocEntry, int, int]]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for idx, (entry, start0, end0) in enumerate(ranges, start=1):
            pdf_bytes = split_pdf(reader, start0, end0)
            safe_title = sanitize_filename(entry.title)
            filename = f"{idx:02d} - {safe_title} (p{start0+1}-p{end0+1}).pdf"
            zf.writestr(filename, pdf_bytes)
    return out.getvalue()


# ============================================================
# UI
# ============================================================

st.set_page_config(
    page_title="Separar PDF por capítulos (Índice Geral)",
    page_icon="📚",
    layout="wide",
)

st.title("📚 Separar PDF por capítulos usando o “Índice Geral”")
st.caption("Fluxo: enviar PDF → extrair índice → revisar/ajustar → gerar capítulos → baixar .zip")

with st.sidebar:
    st.header("Configurações")
    keyword = st.text_input("Cabeçalho do índice", value="Índice Geral")
    max_scan = st.slider("Escanear (páginas iniciais)", 5, 150, 30)
    extra_after = st.slider("Ler páginas adicionais após o índice", 0, 15, 3)
    st.divider()
    page_offset = st.number_input(
        "Offset de página (se índice ≠ PDF)",
        value=0,
        step=1,
        help="Use se a numeração do índice não bate com a posição real do PDF. Ex: índice diz 1 mas no PDF é 7 => offset = +6."
    )

uploaded = st.file_uploader("Envie o PDF grande", type=["pdf"])

if not uploaded:
    st.info("Envie um PDF para começar.")
    st.stop()

pdf_bytes = uploaded.read()

try:
    reader = load_pdf(pdf_bytes)
except Exception as e:
    st.error(f"Falha ao abrir o PDF: {e}")
    st.stop()

total_pages = len(reader.pages)
st.write(f"**Total de páginas no PDF:** {total_pages}")

# 1) Detectar índice
st.subheader("1) Detecção do Índice Geral")
index_pages = find_index_pages(reader, keyword=keyword, max_pages_scan=max_scan)

c1, c2 = st.columns([1, 1])

with c1:
    if index_pages:
        st.success(f"Encontrei '{keyword}' nas páginas (1-based): " + ", ".join(str(p+1) for p in index_pages))
        chosen_index_page0 = index_pages[0]
        st.write(f"Usando a primeira ocorrência como índice: **página {chosen_index_page0 + 1}**")
    else:
        chosen_index_page0 = None
        st.warning(f"Não encontrei '{keyword}' nas primeiras {max_scan} páginas.")

with c2:
    if chosen_index_page0 is not None:
        preview = extract_page_text(reader, chosen_index_page0)
        if preview.strip():
            st.text_area("Prévia do texto extraído (índice)", value=preview[:6000], height=220)
        else:
            st.warning("Texto extraído veio vazio. Pode ser PDF escaneado (imagem) ou texto não extraível.")
    else:
        st.info("Sem prévia porque o índice não foi detectado.")

# 2) Extrair capítulos
st.subheader("2) Extrair capítulos e páginas do índice")

entries = []
if chosen_index_page0 is not None:
    entries = parse_toc_from_reader(reader, chosen_index_page0, extra_after=extra_after)

if entries:
    st.success(f"Extraí **{len(entries)}** entradas automaticamente. Revise/ajuste abaixo.")
else:
    st.warning(
        "Não consegui extrair automaticamente as entradas.\n\n"
        "Você pode ajustar as configurações (scan/keyword/extra) ou preencher manualmente a tabela."
    )

default_df = pd.DataFrame([{"Título": e.title, "Página (1-based)": e.start_page_1based} for e in entries])
if default_df.empty:
    default_df = pd.DataFrame([{"Título": "", "Página (1-based)": 1}])

edited_df = st.data_editor(
    default_df,
    num_rows="dynamic",
    use_container_width=True,
    column_config={
        "Título": st.column_config.TextColumn(required=True),
        "Página (1-based)": st.column_config.NumberColumn(min_value=1, max_value=total_pages, step=1, required=True),
    },
)

manual_entries: List[TocEntry] = []
for _, row in edited_df.iterrows():
    title = str(row.get("Título", "")).strip()
    page = safe_int(row.get("Página (1-based)", None), default=None)
    if title and page:
        manual_entries.append(TocEntry(title=title, start_page_1based=page))

if not manual_entries:
    st.error("Adicione pelo menos 1 linha válida (Título + Página).")
    st.stop()

# 3) Construir ranges
st.subheader("3) Intervalos que serão gerados")
ranges = build_ranges(manual_entries, total_pages=total_pages, page_offset=int(page_offset))

if not ranges:
    st.error("Com o offset atual, nenhuma página válida foi encontrada. Ajuste o offset ou as páginas.")
    st.stop()

ranges_df = pd.DataFrame([
    {
        "Capítulo": e.title,
        "Início (página real no PDF)": start0 + 1,
        "Fim (página real no PDF)": end0 + 1,
        "Total de páginas": (end0 - start0 + 1),
    }
    for (e, start0, end0) in ranges
])
st.dataframe(ranges_df, use_container_width=True, height=280)

# 4) Gerar zip
st.subheader("4) Exportar capítulos")

left, right = st.columns([1, 2])
with left:
    do_split = st.button("Gerar .zip com capítulos", type="primary")

with right:
    st.caption("O app divide do início de um capítulo até a página anterior ao próximo. O último vai até o final do PDF.")

if do_split:
    with st.spinner("Gerando PDFs e compactando..."):
        zip_bytes = make_zip(reader, ranges)

    base_name = uploaded.name
    if base_name.lower().endswith(".pdf"):
        base_name = base_name[:-4]

    st.success("Pronto! Baixe o .zip:")
    st.download_button(
        "⬇️ Baixar capítulos (.zip)",
        data=zip_bytes,
        file_name=f"{sanitize_filename(base_name)} - capitulos.zip",
        mime="application/zip",
    )
