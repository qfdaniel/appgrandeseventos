import streamlit as st
import pandas as pd
import gspread
from google.oauth2.service_account import Credentials
from datetime import datetime, date
from zoneinfo import ZoneInfo
import re
import base64
import unicodedata
from pathlib import Path
from typing import Optional, Dict, List

# ================= AJUSTES RÁPIDOS (estilo) =================
BTN_HEIGHT = "3.8em"   # Altura de TODOS os botões
BTN_GAP    = "0px"      # Espaçamento vertical unificado
ABAS_SISTEMA = ["PAINEL", "Abordagem", "Tabela UTE", "Escala", "LISTAS"] 
# ============================================================

# --- CONFIG DA PÁGINA ---
st.set_page_config(
    page_title="AppEventos",
    page_icon="anatel.png",
    layout="centered",
    initial_sidebar_state="collapsed"
)

# --- CONSTANTES ---
TITULO_PRINCIPAL = "AppEventos"
OBRIG = ":red[**\\***]"

# --- HELPER: NORMALIZAR TEXTO ---
def _normalize_text(s: str) -> str:
    if s is None: return ""
    s = str(s)
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return s.strip().lower()

def _parse_faixa_etiqueta(texto: str):
    """Extrai (inicio, fim) de uma etiqueta única ('0004') ou faixa ('0001 a 0006')."""
    txt = str(texto or "").strip()
    if not txt:
        return None
    m = re.search(r"(\d+)\s*(?:a|à|-|até)\s*(\d+)", txt, re.IGNORECASE)
    if m:
        inicio, fim = int(m.group(1)), int(m.group(2))
        return (min(inicio, fim), max(inicio, fim))
    nums = re.findall(r"\d+", txt)
    if len(nums) == 1:
        n = int(nums[0])
        return (n, n)
    return None

def _faixas_se_sobrepoem(faixa_a: str, faixa_b: str) -> bool:
    """Verifica se duas etiquetas ou faixas possuem sobreposição numérica."""
    pa = _parse_faixa_etiqueta(faixa_a)
    pb = _parse_faixa_etiqueta(faixa_b)
    if pa and pb:
        return max(pa[0], pb[0]) <= min(pa[1], pb[1])
    na, nb = _normalize_text(faixa_a), _normalize_text(faixa_b)
    return bool(na and nb and na == nb)

def _match_etiqueta_faixa(termo: str, texto_etiqueta: str) -> bool:
    """Verifica se um número buscado (ex: '0004') está contido em uma etiqueta única ou faixa (ex: '0001 a 0006')."""
    t = (termo or "").strip()
    if not t.isdigit():
        return False
    alvo = int(t)
    p = _parse_faixa_etiqueta(texto_etiqueta)
    if p:
        return p[0] <= alvo <= p[1]
    return False

def _classificar_coluna_tt(nome_col: str) -> str:
    """Mapeia o nome do cabeçalho da planilha para uma chave padronizada do bloco T&T."""
    s = _normalize_text(nome_col)
    if "entidade" in s: return "Entidade"
    if "pais" in s: return "País"
    if "data" in s or "dia" in s: return "Data"
    if "hora" in s or "hh" in s: return "Hora"
    if "contato" in s: return "Contato"
    if "equip" in s: return "Equipamento"
    if "freq" in s: return "Freq"
    if "banda" in s or "largura" in s or "khz" in s or s == "bw": return "Banda_kHz"
    if "ute" in s: return "UTE?"
    if "qtd" in s or "quant" in s: return "Qtde"
    if "numero" in s or "faixa" in s or "nº" in s or "num" in s: return "Num_Etiqueta"
    if "etiqueta" in s: return "Etiqueta"
    return str(nome_col).strip()

def _index_to_col(idx: int) -> str:
    res = ""
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        res = chr(65 + rem) + res
    return res

# --- MAPA DA CIDADE (Busca Dinâmica de Coordenadas) ---
def get_city_map_url(_client, spreadsheet_id):
    """Busca lat/long nas células AE3/AE4 de qualquer aba de estação e retorna URL do Maps"""
    try:
        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        abas_estacoes = [ws for ws in planilha.worksheets() if ws.title not in ABAS_SISTEMA]
        
        if abas_estacoes:
            aba = abas_estacoes[0]
            lat = aba.cell(3, 31).value
            lon = aba.cell(4, 31).value
            
            if lat and lon:
                lat = str(lat).replace(',', '.').strip()
                lon = str(lon).replace(',', '.').strip()
                return f"https://www.google.com/maps/search/?api=1&query={lat},{lon}"
    except:
        pass
        
    return "https://www.google.com/maps"

IDENT_OPCOES = ["Sinal de dados", "Comunicação relacionada ao evento", "Comunicação não relacionada ao evento", "Espúrio ou Produto de Intermodulação", "Ruído", "Não identificado",]

FAIXA_OPCOES = ["FM", "SMA", "SMM", "SLP", "TV", "SMP", "GNSS", "Satélite", "Radiação Restrita", "SARC"]

EQUIP_TT_OPCOES = [
    "Microfone sem fio",
    "Fone de ouvido sem fio ('retorno')",
    "Rádio portátil ('HT')",
    "Transceptor de câmera",
    "Estação Repetidora",
    "Equip. com modem SMP",
    "Outros"
]

ETIQUETA_TT_OPCOES = ["Autorizado", "Não permitido"]

COLS_PADRAO_TT = ["Entidade", "País", "Data", "Hora", "Contato", "Equipamento", "Freq", "Banda kHz", "UTE?", "Qtde", "Etiqueta", "Número ou Faixa"]

@st.cache_data(ttl=86400, show_spinner=False)
def obter_lista_paises() -> List[str]:
    """Busca lista pública de países em português (API IBGE) com Brasil no topo."""
    try:
        import urllib.request
        import json
        url = "https://servicodados.ibge.gov.br/api/v1/localidades/paises?orderBy=nome"
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=4) as resp:
            dados = json.loads(resp.read().decode('utf-8'))
            paises = sorted(list({item['nome'] for item in dados if 'nome' in item}))
            if "Brasil" in paises:
                paises.remove("Brasil")
            return ["Brasil"] + paises
    except Exception:
        return [
            "Brasil", "África do Sul", "Alemanha", "Angola", "Arábia Saudita", "Argentina",
            "Austrália", "Áustria", "Bélgica", "Bolívia", "Cabo Verde", "Canadá", "Chile",
            "China", "Colômbia", "Coreia do Sul", "Costa Rica", "Cuba", "Dinamarca", "Egito",
            "Emirados Árabes Unidos", "Equador", "Espanha", "Estados Unidos", "Finlândia",
            "França", "Grécia", "Guiana", "Holanda (Países Baixos)", "Hungria", "Índia",
            "Indonésia", "Inglaterra / Reino Unido", "Irã", "Irlanda", "Israel", "Itália",
            "Jamaica", "Japão", "Marrocos", "México", "Moçambique", "Nigéria", "Noruega",
            "Nova Zelândia", "Panamá", "Paraguai", "Peru", "Polônia", "Portugal", "Quênia",
            "República Dominicana", "República Tcheca", "Romênia", "Rússia", "Senegal",
            "Singapura", "Suécia", "Suíça", "Suriname", "Tailândia", "Turquia", "Ucrânia",
            "Uruguai", "Venezuela", "Vietnã", "Outro"
        ]

# --- CONEXÃO GSPREAD ---
@st.cache_resource(ttl=3600, show_spinner=False)
def obter_cliente_gspread():
    try:
        info = st.secrets["gcp_service_account"]
        creds = Credentials.from_service_account_info(info, scopes=[
            "https://www.googleapis.com/auth/spreadsheets",
            "https://www.googleapis.com/auth/drive"
        ])
        return gspread.authorize(creds)
    except Exception as e:
        st.error(f"Erro na autenticação: {e}")
        return None

# --- BUSCA DE PLANILHAS ---
def buscar_planilhas(client):
    if not client: return {}
    try:
        arquivos = client.list_spreadsheet_files()
        planilhas = {}
        termo = "monitoracao"
        
        for arq in arquivos:
            nome_real = arq['name']
            file_id = arq['id']
            nome_norm = ''.join(c for c in unicodedata.normalize('NFD', nome_real) if unicodedata.category(c) != 'Mn').lower()
            
            if termo in nome_norm:
                nome_exibicao = nome_real.replace("Monitoração - ", "").replace("Monitoracao - ", "").replace("MONITORAÇÃO - ", "")
                planilhas[nome_exibicao] = file_id
        
        return planilhas
    except Exception as e:
        st.error(f"Erro ao listar arquivos: {e}")
        return {}

def abrir_planilha_selecionada(_client, spreadsheet_id):
    return _client.open_by_key(spreadsheet_id)

def _img_b64(path: str) -> Optional[str]:
    p = Path(path)
    if not p.exists(): return None
    return base64.b64encode(p.read_bytes()).decode("utf-8")

# --- LISTAR ABAS ---
@st.cache_data(ttl=150, show_spinner=False)
def listar_abas_estacoes(_client, spreadsheet_id):
    try:
        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        todas = [ws.title for ws in planilha.worksheets()]
        estacoes = [t for t in todas if t not in ABAS_SISTEMA]
        return estacoes
    except:
        return []

@st.cache_data(ttl=60, show_spinner=False)
def carregar_registros_tt(_client, spreadsheet_id):
    """Lê dinamicamente cabeçalhos e registros de T&T (a partir de AD1 até AN) na aba Abordagem."""
    try:
        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        aba = planilha.worksheet("Abordagem")
        raw = aba.get("AD1:AO")
        if not raw:
            return COLS_PADRAO_TT, []

        headers = [str(c).strip() for c in raw[0]]
        while headers and headers[-1] == "":
            headers.pop()
        if not headers:
            headers = list(COLS_PADRAO_TT)

        n_cols = len(headers)
        rows = []
        for r in raw[1:]:
            if any(str(c).strip() != "" for c in r[:n_cols]):
                rows.append([str(r[i]).strip() if i < len(r) else "" for i in range(n_cols)])
        return headers, rows
    except Exception:
        return COLS_PADRAO_TT, []

def verificar_conflito_etiqueta(client, spreadsheet_id, num_etiqueta_str: str) -> Optional[str]:
    """Verifica se o número ou faixa informada já foi usada em qualquer registro T&T existente."""
    alvo = (num_etiqueta_str or "").strip()
    if not alvo:
        return None

    headers, rows = carregar_registros_tt(client, spreadsheet_id)
    if not rows:
        return None

    chaves = [_classificar_coluna_tt(h) for h in headers]
    if "Num_Etiqueta" not in chaves:
        return None

    idx_num  = chaves.index("Num_Etiqueta")
    idx_etiq = chaves.index("Etiqueta") if "Etiqueta" in chaves else None
    idx_ent  = chaves.index("Entidade") if "Entidade" in chaves else None
    idx_eq   = chaves.index("Equipamento") if "Equipamento" in chaves else None

    for r in rows:
        existente = r[idx_num] if idx_num < len(r) else ""
        if existente and _faixas_se_sobrepoem(alvo, existente):
            detalhes = [f"Nº {existente}"]
            if idx_etiq is not None and idx_etiq < len(r) and r[idx_etiq]:
                detalhes.append(f"Etiqueta: {r[idx_etiq]}")
            if idx_ent is not None and idx_ent < len(r) and r[idx_ent]:
                detalhes.append(f"Entidade: {r[idx_ent]}")
            if idx_eq is not None and idx_eq < len(r) and r[idx_eq]:
                detalhes.append(f"Equip.: {r[idx_eq]}")
            return " | ".join(detalhes)
    return None

def _parse_freq_num(valor: str) -> Optional[float]:
    txt = str(valor or "").strip()
    if not txt:
        return None
    try:
        v = float(txt.replace(",", "."))
        return round(v, 6) if v > 0 else None
    except ValueError:
        return None

def _parse_bw_khz(valor: str) -> float:
    txt = str(valor or "").strip()
    if not txt:
        return 0.0
    try:
        v = float(txt.replace(",", "."))
        return v if v > 0 else 0.0
    except ValueError:
        return 0.0

def _avaliar_conflito_espectral(f_nova_mhz: float, bw_nova_khz: float, f_exist_mhz: float, bw_exist_khz: float) -> Optional[str]:
    """Compara duas emissões em Hz inteiros. Retorna 'EXATA', 'SOBREPOSICAO' ou None."""
    dist_hz = abs(round(f_nova_mhz * 1_000_000) - round(f_exist_mhz * 1_000_000))
    if dist_hz == 0:
        return "EXATA"

    bw1_hz = round(bw_exist_khz * 1_000) if bw_exist_khz > 0 else 0
    bw2_hz = round(bw_nova_khz * 1_000) if bw_nova_khz > 0 else 0

    if bw1_hz == 0 and bw2_hz == 0:
        return None
    if bw1_hz > 0 and bw2_hz > 0:
        return "SOBREPOSICAO" if (2 * dist_hz) < (bw1_hz + bw2_hz) else None
    return "SOBREPOSICAO" if (2 * dist_hz) <= (bw1_hz + bw2_hz) else None

def verificar_conflito_frequencia_tt(client, spreadsheet_id, freqs_digitadas: List[str], largura_nova_khz: str = "") -> List[str]:
    """Verifica frequência exata ou sobreposição de largura (Banda kHz) nos registros T&T cadastrados."""
    alvos = []
    vistos = set()
    for f in freqs_digitadas:
        f_str = (f or "").strip()
        f_num = _parse_freq_num(f_str)
        if f_num is not None and f_num not in vistos:
            vistos.add(f_num)
            alvos.append((f_str, f_num))
    if not alvos:
        return []

    headers, rows = carregar_registros_tt(client, spreadsheet_id)
    if not rows:
        return []

    chaves = [_classificar_coluna_tt(h) for h in headers]
    if "Freq" not in chaves:
        return []

    idx_freq = chaves.index("Freq")
    idx_bw   = chaves.index("Banda_kHz") if "Banda_kHz" in chaves else None
    idx_ent  = chaves.index("Entidade") if "Entidade" in chaves else None
    idx_eq   = chaves.index("Equipamento") if "Equipamento" in chaves else None
    idx_etiq = chaves.index("Etiqueta") if "Etiqueta" in chaves else None
    idx_num  = chaves.index("Num_Etiqueta") if "Num_Etiqueta" in chaves else None

    bw_nova = _parse_bw_khz(largura_nova_khz)
    conflitos = []

    for f_str, f_num in alvos:
        for r in rows:
            cell_freq = r[idx_freq] if idx_freq < len(r) else ""
            if not cell_freq:
                continue
            bw_exist_str = r[idx_bw] if (idx_bw is not None and idx_bw < len(r)) else ""
            bw_exist = _parse_bw_khz(bw_exist_str)

            partes = [p.strip() for p in re.split(r"[;/\n]+", str(cell_freq)) if p.strip()]
            for p in partes:
                f_exist = _parse_freq_num(p)
                if f_exist is None:
                    continue
                tipo = _avaliar_conflito_espectral(f_num, bw_nova, f_exist, bw_exist)
                if not tipo:
                    continue

                if tipo == "EXATA":
                    desc_freq = f"{f_str} MHz (exata)"
                else:
                    if bw_exist > 0:
                        desc_freq = f"{f_str} MHz (sobrepõe {p} MHz / BW {bw_exist_str} kHz)"
                    else:
                        desc_freq = f"{f_str} MHz (sobrepõe {p} MHz)"

                detalhes = [desc_freq]
                if idx_ent is not None and idx_ent < len(r) and r[idx_ent]:
                    detalhes.append(f"Entidade: {r[idx_ent]}")
                if idx_eq is not None and idx_eq < len(r) and r[idx_eq]:
                    detalhes.append(f"Equip.: {r[idx_eq]}")
                if idx_etiq is not None and idx_etiq < len(r) and r[idx_etiq]:
                    detalhes.append(f"Etiqueta: {r[idx_etiq]}")
                if idx_num is not None and idx_num < len(r) and r[idx_num]:
                    detalhes.append(f"Nº {r[idx_num]}")
                conflitos.append(" | ".join(detalhes))
    return conflitos
    
@st.cache_data(ttl=150, show_spinner=False)
def carregar_ute_para_verificacao(_client, spreadsheet_id) -> List[List[str]]:
    """Lê colunas A:H da Tabela UTE para checagem rápida de frequência e largura."""
    try:
        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        aba = planilha.worksheet("Tabela UTE")
        raw = aba.get("A2:H")
        if not raw:
            return []
        return [
            [str(r[i]).strip() if i < len(r) else "" for i in range(8)]
            for r in raw
            if len(r) > 4 and str(r[4]).strip() != ""
        ]
    except Exception:
        return []

def verificar_frequencia_ute_tt(client, spreadsheet_id, freqs_digitadas: List[str], largura_nova_khz: str = "") -> List[str]:
    """Verifica frequência exata ou sobreposição de largura (kHz) na aba Tabela UTE."""
    alvos = []
    vistos = set()
    for f in freqs_digitadas:
        f_str = (f or "").strip()
        f_num = _parse_freq_num(f_str)
        if f_num is not None and f_num not in vistos:
            vistos.add(f_num)
            alvos.append((f_str, f_num))
    if not alvos:
        return []

    rows_ute = carregar_ute_para_verificacao(client, spreadsheet_id)
    if not rows_ute:
        return []

    bw_nova = _parse_bw_khz(largura_nova_khz)
    achados = []

    for f_str, f_num in alvos:
        for r in rows_ute:
            entidade   = r[0]
            local      = r[3]
            cell_freq  = r[4]
            bw_ute_str = r[5]
            processo   = r[7]
            bw_ute     = _parse_bw_khz(bw_ute_str)

            partes = [p.strip() for p in re.split(r"[;/\n]+", str(cell_freq)) if p.strip()]
            for p in partes:
                f_ute = _parse_freq_num(p)
                if f_ute is None:
                    continue
                tipo = _avaliar_conflito_espectral(f_num, bw_nova, f_ute, bw_ute)
                if not tipo:
                    continue

                if tipo == "EXATA":
                    desc_freq = f"{f_str} MHz (exata)"
                else:
                    if bw_ute > 0:
                        desc_freq = f"{f_str} MHz (sobrepõe {p} MHz / BW {bw_ute_str} kHz)"
                    else:
                        desc_freq = f"{f_str} MHz (sobrepõe {p} MHz)"

                detalhes = [desc_freq]
                if entidade: detalhes.append(f"Entidade: {entidade}")
                if local:    detalhes.append(f"Local: {local}")
                if processo: detalhes.append(f"SEI: {processo}")
                achados.append(" | ".join(detalhes))
    return achados
# --- HEADER ---
def render_header(imagem_esq: str = "anatel.png", imagem_dir: str = "anatelS.png", show_logout: bool = False):
    b64_esq = _img_b64(imagem_esq)
    tag_esq = f'<img class="hdr-img" src="data:image/png;base64,{b64_esq}" alt="Logo Esq">' if b64_esq else ""
    
    b64_dir = _img_b64(imagem_dir)
    tag_dir = f'<img class="hdr-img" src="data:image/png;base64,{b64_dir}" alt="Logo Dir">' if b64_dir else ""
    
    evento_atual = st.session_state.get('evento_nome', '')

    st.markdown(
        f"""
        <div class="header-grid">
            <div style="text-align: right;">{tag_esq}</div>
            <div class="hdr-title">{TITULO_PRINCIPAL}</div>
            <div style="text-align: left;">{tag_dir}</div>
        </div>
        """,
        unsafe_allow_html=True
    )

    if evento_atual:
        if show_logout:
            if st.button(f"Evento selecionado: {evento_atual} 🔄", key="btn_trocar_evento_texto", help="Clique para trocar de evento"):
                for key in ['evento_nome', 'spreadsheet_id', 'view']:
                    if key in st.session_state:
                        del st.session_state[key]
                st.rerun()
        else:
            st.markdown(
                f"<div style='text-align:center; color:#2E7D32; margin:0; font-size: 0.85rem; font-weight: 600; margin-top: -0.5px; margin-bottom: 0px; font-family: sans-serif;'>Evento selecionado: {evento_atual}</div>",
                unsafe_allow_html=True
            )

    st.markdown(
        """
        <hr style='
            margin-top: -100px !important; 
            margin-bottom: 2px !important; 
            border: 0; 
            border-top: 1px solid #ccc;
        '>
        """, 
        unsafe_allow_html=True
    )

#/* --- CSS --- */#
st.markdown(f"""
<style>
  :root {{ --btn-height: {BTN_HEIGHT}; --btn-gap: {BTN_GAP}; --btn-font: 1.02em; }}
  
  div[data-testid="stAppViewBlockContainer"] {{
      opacity: 1 !important;
      transition: none !important;
  }}
  
  div[data-stale="true"], 
  div[data-testid="stFormSubmitButton"] > button:active {{
      opacity: 1 !important;
      transition: none !important;
      filter: none !important;
  }}
  
  div[data-testid="stStatusWidget"] {{
      visibility: hidden;
  }}
  
  .stApp {{ 
      background-color: #F1F8E9; 
  }}

  .stWidgetLabel, label, p, .stMarkdown {{
      color: #000000 !important;
  }}

  input, textarea, select, div[data-baseweb="select"] {{
      color: #000000 !important;
      background-color: #FFFFFF !important;
      -webkit-text-fill-color: #000000 !important;
  }}

  .stButton > button, 
  .app-btn, 
  div[data-testid="stLinkButton"] a,
  button[data-testid="stFormSubmitButton"] {{
      color: #FFFFFF !important;
      -webkit-text-fill-color: #FFFFFF !important;
  }}

  .block-container {{ 
      max-width: 760px; 
      padding-top: 10px !important;
      padding-bottom: 1.9rem; 
      margin: 0 auto;
  }}

  .header-grid {{
      display: grid;
      grid-template-columns: 1fr auto 1fr;
      align-items: center;
      gap: 10px;
      width: 100%;
      margin-bottom: 0px;
  }}

  .stApp {{ background-color: #F1F8E9; }}
  #MainMenu, footer, header {{ visibility: hidden; }}
  div[data-testid="stWidgetLabel"] > label {{ color:#000 !important; text-shadow: 0 1px 0 rgba(0,0,0,.05); }}
  
  hr {{ margin-top: 0 !important; margin-bottom: 0 !important; }}

  .hdr-img {{ height: 55px; object-fit: contain; }}
  
  .hdr-title {{
      margin: 0; 
      color: #1A311F; 
      font-weight: 800; 
      font-size: 1.7rem; 
      line-height: 1.1; 
      text-shadow: 1px 1px 0 rgba(255,255,255,.35), 0 1px 2px rgba(0,0,0,.28);
      font-family: sans-serif; 
      text-align: center; 
      white-space: normal;
  }}

  @media (max-width: 480px) {{
      .hdr-img {{ height: 38px; }}
      .hdr-title {{ font-size: 1.3rem; }} 
      .header-grid {{ gap: 5px; }}
  }}

  /* --- 3. BOTÕES PADRÃO --- */
  .stButton:not(.st-key-btn_trocar_evento_texto) > button, .app-btn, div[data-testid="stLinkButton"] a {{
    width: 100% !important;
    height: var(--btn-height); min-height: var(--btn-height);
    font-size: var(--btn-font) !important; font-weight: 600 !important;
    border-radius: 8px !important; border: 3.4px solid #54515c !important;
    color: white !important; background: linear-gradient(to bottom, #14337b, #4464A7) !important;
    box-shadow: 2px 2px 5px rgba(0,0,0,.3) !important;
    margin: 0 auto var(--btn-gap) auto !important;
    display: flex; align-items: center; justify-content: center;
    text-decoration: none !important;
  }}
  
  div[data-testid="stForm"] .stButton > button:hover {{
    background: linear-gradient(to bottom, #9ccc65, #AED581) !important;
    border-color: #7cb342 !important;
    color: white !important;
  }}

  /* --- 4. TEXTO DE TROCA DE EVENTO --- */
  div.stElementContainer:has(div.st-key-btn_trocar_evento_texto) {{
    margin-bottom: -25px !important; 
  }}

  div.stElementContainer:has(div.st-key-btn_trocar_evento_texto),
  div.st-key-btn_trocar_evento_texto {{
    display: flex !important; width: 100% !important;
    justify-content: center !important; align-items: center !important;
    margin-top: 0px;
  }}
  
  div.st-key-btn_trocar_evento_texto button {{
    background: transparent !important; 
    border: none !important; 
    box-shadow: none !important;
    color: #2E7D32 !important; 
    font-size: 0.85rem !important; 
    font-weight: 600 !important;
    min-height: 0px !important;
    height: 26px !important;
    padding: 0 !important;
    display: flex !important;
    align-items: center !important;
    justify-content: center !important;
    margin: 0 auto !important;
  }}
  
  div.st-key-btn_trocar_evento_texto button p {{
    margin: 0 !important;
    padding: 0 !important;
    line-height: 1 !important;
    padding-top: 2px !important;
  }}
  
  div.st-key-btn_trocar_evento_texto button:hover {{
    color: #1b5e20 !important; text-decoration: underline !important;
    transform: scale(1.05) !important; background: transparent !important;
  }}

  /* --- 5. ESPAÇAMENTO DA LINHA PARA O PRIMEIRO BOTÃO --- */
  div[data-testid="stElementContainer"]:has(#marker-vermelho) {{
      margin-top: -12.5px !important;
      margin-bottom: 0px !important;
      line-height: 0;
  }}

  #marker-vermelho {{ display: none; }}
  
  /* 1º Botão após o marker (Equipamento T&T) -> FUNDO PRETO */
  div[data-testid="stElementContainer"]:has(#marker-vermelho) + div[data-testid="stElementContainer"] .stButton > button,
  div.st-key-btn_tt .stButton > button,
  div.st-key-btn_tt > button {{
    background: linear-gradient(to bottom, #111111, #2b2b2b) !important;
    border-color: #000000 !important;
    color: #FFFFFF !important;
  }}

  /* 2º, 3º e 4º Botões após o marker (Inserir, Tratar, Jammer) -> FUNDO VERMELHO */
  div[data-testid="stElementContainer"]:has(#marker-vermelho) ~ div[data-testid="stElementContainer"]:nth-of-type(3) .stButton > button,
  div[data-testid="stElementContainer"]:has(#marker-vermelho) ~ div[data-testid="stElementContainer"]:nth-of-type(4) .stButton > button,
  div[data-testid="stElementContainer"]:has(#marker-vermelho) ~ div[data-testid="stElementContainer"]:nth-of-type(5) .stButton > button {{
    background: linear-gradient(to bottom, #c62828, #e53935) !important;
    border-color: #a92222 !important;
  }}

  /* Botões de Link (Mapa e Tradutor) -> FUNDO VERDE */
  div[data-testid="stLinkButton"] a[href*="translate.google.com"],
  div[data-testid="stLinkButton"] a[href*="maps.google"],
  div[data-testid="stLinkButton"] a[href*="google.com/maps"] {{
    background: linear-gradient(to bottom, #2e7d32, #4caf50) !important;
    border-color: #1b5e20 !important;
  }}

  #marker-bsr-erb-form {{ display: none; }}
  div[data-testid="stElementContainer"]:has(#marker-bsr-erb-form) ~ div[data-testid="stElementContainer"] div[data-testid="stForm"] .stButton > button {{
    background: linear-gradient(to bottom, #2e7d32, #4caf50) !important;
    border-color: #1b5e20 !important;
  }}
  
  .confirm-warning{{ background: linear-gradient(to bottom, #f0ad4e, #ec971f); color:#333 !important; font-weight:600; text-align:center; padding:1rem; border-radius:8px; margin-bottom:1rem; border: 1px solid #d58512; }}
  .info-green {{ background: linear-gradient(to bottom, #1b5e20, #2e7d32); color: #fff; font-weight: 700; text-align: center; padding: .8rem 1rem; border-radius: 8px; margin: .25rem 0 1rem; }}
  
  .ute-table {{ width: 100%; border-collapse: collapse; margin-bottom: 1.5rem; }}
  .ute-table th, .ute-table td {{ border: 1px solid #ddd; padding: 8px; text-align: center; }}
  .ute-table th {{ background-color: #f2f2f2; color: #333; }}
  .copyable-cell {{ cursor: pointer; color: #14337b; font-weight: bold; }}
  .copyable-cell:hover {{ text-decoration: underline; background-color: #f0f0f0; }}

 /* Força texto branco em todos os alertas de fundo vermelho e azul */
  div[style*="d32f2f" i],
  div[style*="d32f2f" i] *,
  div[style*="211, 47, 47"],
  div[style*="211, 47, 47"] *,
  div[style*="1565c0" i],
  div[style*="1565c0" i] *,
  div[style*="21, 101, 192"],
  div[style*="21, 101, 192"] * {{
      color: #FFFFFF !important;
      -webkit-text-fill-color: #FFFFFF !important;
  }}
</style>
""", unsafe_allow_html=True)

# ===================== HELPERS =====================

def verificar_frequencia_existente(client, spreadsheet_id, freq_digitada):
    """Verifica se a frequência existe nas abas de Abordagem, UTE ou Estações"""
    if not freq_digitada or freq_digitada <= 0:
        return None
    
    try:
        f_val = round(float(freq_digitada), 3)
        planilha = abrir_planilha_selecionada(client, spreadsheet_id)
        
        aba_abord = planilha.worksheet("Abordagem")
        col_m = aba_abord.col_values(13) 
        for val in col_m[1:]:
            try:
                if round(float(str(val).replace(",", ".")), 3) == f_val:
                    return "Abordagem"
            except: continue

        aba_ute = planilha.worksheet("Tabela UTE")
        col_e = aba_ute.col_values(5)
        for val in col_e[1:]:
            try:
                if round(float(str(val).replace(",", ".")), 3) == f_val:
                    return "Tabela UTE"
            except: continue

        estacoes = listar_abas_estacoes(client, spreadsheet_id)
        for nome_est in estacoes:
            aba_est = planilha.worksheet(nome_est)
            col_f = aba_est.col_values(6)
            for val in col_f[1:]:
                try:
                    if round(float(str(val).replace(",", ".")), 3) == f_val:
                        return f"Estação {nome_est}"
                except: continue
                
    except Exception:
        pass
    return None

@st.cache_data(ttl=3600, show_spinner=False)
def obter_fuso_horario_evento(_client, spreadsheet_id):
    """Busca lat/long e converte para o fuso horário local. Falha para Brasília."""
    fuso_padrao = "America/Sao_Paulo"
    try:
        from timezonefinder import TimezoneFinder
        
        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        abas_estacoes = [ws for ws in planilha.worksheets() if ws.title not in ABAS_SISTEMA]
        
        if abas_estacoes:
            aba = abas_estacoes[0]
            lat_str = aba.cell(3, 31).value
            lon_str = aba.cell(4, 31).value
            
            if lat_str and lon_str:
                lat = float(str(lat_str).replace(',', '.').strip())
                lon = float(str(lon_str).replace(',', '.').strip())
                
                tf = TimezoneFinder()
                fuso_encontrado = tf.timezone_at(lng=lon, lat=lat)
                if fuso_encontrado:
                    return fuso_encontrado
    except Exception:
        pass
        
    return fuso_padrao

def _first_col_match(columns, *preds):
    for c in columns:
        s = (c or "").strip().lower()
        for p in preds:
            if p(s): return c
    return None

def _col_to_index(letter: str) -> int:
    letter = (letter or "").upper()
    res = 0
    for ch in letter:
        if not ('A' <= ch <= 'Z'): continue
        res = res * 26 + (ord(ch) - ord('A') + 1)
    return res

def _first_empty_row_in_block(aba, start_col_letter: str, end_col_letter: str) -> int:
    start_idx = _col_to_index(start_col_letter)
    end_idx   = _col_to_index(end_col_letter)
    max_len = 1
    for idx in range(start_idx, end_idx + 1):
        try:
            vals = aba.col_values(idx)
            if len(vals) > max_len: max_len = len(vals)
        except: pass
    return max_len + 1

def _first_row_where_col_empty(aba, col_letter: str, start_row: int = 2) -> int:
    col_idx = _col_to_index(col_letter)
    try: col_vals = aba.col_values(col_idx)
    except: col_vals = []
    if len(col_vals) < start_row: return start_row
    for i in range(start_row-1, len(col_vals)):
        if (col_vals[i] or "").strip() == "": return i + 1
    return len(col_vals) + 1

def _next_sequential_id(aba, col_letter: str = "H", start_row: int = 2) -> str:
    col_idx = _col_to_index(col_letter)
    try: 
        col_vals = aba.col_values(col_idx)
    except: 
        col_vals = []
    
    max_num = 0
    for i, v in enumerate(col_vals, start=1):
        if i < start_row: continue
        s = (v or "").strip()
        if not s: continue
        
        match = re.search(r"Abo-(\d+)", s, re.IGNORECASE)
        if match:
            try:
                n = int(match.group(1))
                if n > max_num: max_num = n
            except: pass
            
    proximo = max_num + 1
    return f"Abo-{proximo:02d}"

def _valid_neg_coord(value: str) -> bool:
    if value is None: return True
    v = value.strip()
    if v == "": return True
    return re.match(r"^-\d+\.\d{6}$", v) is not None

# ===================== FUNÇÕES DE CARGA =====================

def verificar_frequencia_global(client, spreadsheet_id, freq_digitada):
    if freq_digitada <= 0:
        return None
    try:
        f_val = round(float(freq_digitada), 3)
        planilha = abrir_planilha_selecionada(client, spreadsheet_id)
        
        aba_abord = planilha.worksheet("Abordagem")
        col_m = aba_abord.col_values(13)
        for val in col_m[1:]:
            try:
                if round(float(str(val).replace(",", ".")), 3) == f_val: 
                    return "Abordagem"
            except: continue

        aba_ute = planilha.worksheet("Tabela UTE")
        entidades = aba_ute.col_values(1)
        freqs_ute = aba_ute.col_values(5)
        
        for i in range(1, len(freqs_ute)):
            try:
                if round(float(str(freqs_ute[i]).replace(",", ".")), 3) == f_val: 
                    entidade = entidades[i] if i < len(entidades) else "Não identificada"
                    return f"UTE [Entidade: {entidade}]"
            except: continue

        estacoes = listar_abas_estacoes(client, spreadsheet_id)
        for nome_est in estacoes:
            aba_est = planilha.worksheet(nome_est)
            col_f = aba_est.col_values(6)
            for val in col_f[1:]:
                try:
                    if round(float(str(val).replace(",", ".")), 3) == f_val: 
                        return f"Estação {nome_est}"
                except: continue
    except: pass
    return None

@st.cache_data(ttl=150, show_spinner=False)
def carregar_dados_ute(_client, spreadsheet_id):
    try:
        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        aba = planilha.worksheet("Tabela UTE")
        matriz = aba.get_all_values()
        if not matriz or len(matriz) < 2: return pd.DataFrame()
        dados = []
        for row in matriz[1:]:
            if len(row) > 7:
                dados.append({
                    "País/Entidade": row[0], 
                    "Local": row[3],
                    "Frequência (MHz)": row[4],
                    "Processo SEI": row[7]
                })
        df = pd.DataFrame(dados)
        df = df[df["Processo SEI"].str.strip() != ""]
        return df
    except Exception:
        return pd.DataFrame()

@st.cache_data(ttl=150, show_spinner=False)
def carregar_pendencias_painel_mapeadas(_client, spreadsheet_id):
    try:
        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        aba = planilha.worksheet("PAINEL")
        matriz = aba.get("A1:AF")
        if not matriz or len(matriz) < 2: return pd.DataFrame()

        header, rows = matriz[0], matriz[1:]
        df = pd.DataFrame(rows, columns=header)
        
        def col_like(*checks):
            return _first_col_match(df.columns, *[(lambda s, c=c: c(s)) for c in checks])

        cols_map = {
            'situ': lambda s: s == "situação" or s == "situacao",
            'est': lambda s: "estação" in s or "estacao" in s,
            'id': lambda s: s == "id",
            'fiscal': lambda s: "fiscal" in s,
            'data': lambda s: s == "data" or s == "dia",
            'hora': lambda s: "hh" in s or "hora" in s,
            'freq': lambda s: "frequência" in s or "frequencia" in s,
            'bw': lambda s: "largura" in s,
            'faixa': lambda s: "faixa" in s and "envolvida" in s,
            'ident': lambda s: "identificação" in s,
            'autz': lambda s: "autorizado" in s,
            'ute': lambda s: s.strip() == "ute" or "ute?" in s,
            'proc': lambda s: "processo" in s and "sei" in s,
            'obs': lambda s: "ocorrência" in s or "observa" in s,
            'cient': lambda s: "ciente" in s,
            'inter': lambda s: "interferente" in s
        }
        
        found_cols = {k: col_like(v) for k, v in cols_map.items()}
        
        if not (found_cols['situ'] and found_cols['est'] and found_cols['id']): return pd.DataFrame()

        situ = df[found_cols['situ']].astype(str).str.strip().str.lower()
        pend = df[situ.eq("pendente")].copy()
        if pend.empty: return pd.DataFrame()

        out = pd.DataFrame()
        out["Local"] = pend[found_cols['est']]
        out["EstacaoRaw"] = pend[found_cols['est']]
        out["ID"] = pend[found_cols['id']]
        
        mappings = [
            ("Fiscal", 'fiscal'), ("Data", 'data'), ("HH:mm", 'hora'),
            ("Frequência (MHz)", 'freq'), ("Largura (kHz)", 'bw'),
            ("Faixa de Frequência Envolvida", 'faixa'), ("Identificação", 'ident'),
            ("Autorizado?", 'autz'), ("UTE?", 'ute'), ("Processo SEI UTE", 'proc'),
            ("Ocorrência (observações)", 'obs'), ("Alguém mais ciente?", 'cient'),
            ("Interferente?", 'inter'), ("Situação", 'situ')
        ]
        for dest, key in mappings:
            out[dest] = pend[found_cols[key]] if found_cols[key] else ""

        out = out.sort_values(by=["Local", "Data"], kind="stable", na_position="last").reset_index(drop=True)
        out["Fonte"] = "PAINEL"
        return out
    except Exception:
        return pd.DataFrame()

@st.cache_data(ttl=150, show_spinner=False)
def carregar_pendencias_abordagem_pendentes(_client, spreadsheet_id):
    try:
        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        aba = planilha.worksheet("Abordagem")
        matriz = aba.get("H1:W")
        if not matriz or len(matriz) < 2: return pd.DataFrame()

        header, rows = matriz[0], matriz[1:]
        
        def get_col(idx_offset): 
            return pd.Series([str(r[idx_offset]).strip() if len(r)>idx_offset else "" for r in rows])

        pend = pd.DataFrame({
            "ID": get_col(0),
            "Local": get_col(1),
            "Fiscal": get_col(2),
            "Data": get_col(3),
            "HH:mm": get_col(4),
            "Frequência (MHz)": get_col(5),
            "Largura (kHz)": get_col(6),
            "Faixa de Frequência Envolvida": get_col(7),
            "Identificação": get_col(8),
            "Autorizado?": get_col(9),
            "UTE?": get_col(10),
            "Processo SEI UTE": get_col(11),
            "Ocorrência (observações)": get_col(12),
            "Alguém mais ciente?": get_col(13),
            "Interferente?": get_col(14),
            "Situação": get_col(15),
            "EstacaoRaw": "ABORDAGEM",
            "Fonte": "ABORDAGEM",
        })

        pend = pend[pend["Situação"].str.lower().str.strip() == "pendente"].copy()
        return pend.sort_values(by=["Local","Data"], kind="stable").reset_index(drop=True)
    except Exception:
        return pd.DataFrame()

@st.cache_data(ttl=150, show_spinner=False)
def carregar_pendencias_todas_estacoes(_client, spreadsheet_id):
    try:
        estacoes = listar_abas_estacoes(_client, spreadsheet_id)
        if not estacoes: return pd.DataFrame()

        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        dfs = []

        for nome_aba in estacoes:
            try:
                aba = planilha.worksheet(nome_aba)
                matriz = aba.get_all_values()
                if not matriz or len(matriz) < 2: continue

                header_idx = 0
                for i in range(min(6, len(matriz))):
                    row_txt = [str(c).lower().strip() for c in matriz[i]]
                    if any("situa" in x for x in row_txt) and (any("id" == x for x in row_txt) or any("data" in x for x in row_txt)):
                        header_idx = i
                        break
                
                header = matriz[header_idx]
                rows = matriz[header_idx+1:]
                
                df = pd.DataFrame(rows, columns=header)
                
                def col_like(*checks):
                    return _first_col_match(df.columns, *[(lambda s, c=c: c(s)) for c in checks])

                cols_map = {
                    'est': lambda s: "estação" in s or "estacao" in s or "local" in s,
                    'situ': lambda s: "situação" in s or "situacao" in s,
                    'id': lambda s: s == "id",
                    'fiscal': lambda s: "fiscal" in s,
                    'data': lambda s: "data" in s or "dia" in s,
                    'hora': lambda s: "hh" in s or "hora" in s,
                    'freq': lambda s: "frequência" in s or "frequencia" in s,
                    'bw': lambda s: "largura" in s,
                    'faixa': lambda s: "faixa" in s,
                    'ident': lambda s: "identificação" in s,
                    'autz': lambda s: "autorizado" in s,
                    'ute': lambda s: "ute" in s,
                    'proc': lambda s: "processo" in s,
                    'obs': lambda s: "ocorrência" in s or "observa" in s,
                    'cient': lambda s: "ciente" in s,
                    'inter': lambda s: "interferente" in s
                }
                
                found = {k: col_like(v) for k, v in cols_map.items()}
                
                if not found['situ']: continue

                situ = df[found['situ']].astype(str).str.strip().str.lower()
                pend = df[situ.eq("pendente")].copy()
                if pend.empty: continue

                out = pd.DataFrame()
                out["ID"] = pend[found['id']] if found['id'] else (pend.iloc[:, 0] if len(pend.columns)>0 else "")
                
                if found['est']: out["Local"] = pend[found['est']]
                elif len(pend.columns) > 1: out["Local"] = pend.iloc[:, 1]
                else: out["Local"] = nome_aba
                
                out["EstacaoRaw"] = nome_aba

                if found['data']:
                    out["Data"] = pend[found['data']]
                else:
                    if len(pend.columns) > 3: out["Data"] = pend.iloc[:, 3] 
                    elif len(pend.columns) > 1: out["Data"] = pend.iloc[:, 1]
                    else: out["Data"] = ""

                mappings = [
                    ("Fiscal", 'fiscal'), ("HH:mm", 'hora'),
                    ("Frequência (MHz)", 'freq'), ("Largura (kHz)", 'bw'),
                    ("Faixa de Frequência Envolvida", 'faixa'), ("Identificação", 'ident'),
                    ("Autorizado?", 'autz'), ("UTE?", 'ute'), ("Processo SEI UTE", 'proc'),
                    ("Ocorrência (observações)", 'obs'), ("Alguém mais ciente?", 'cient'),
                    ("Interferente?", 'inter'), ("Situação", 'situ')
                ]
                
                for dest, key in mappings:
                    out[dest] = pend[found[key]] if found[key] else ""

                out["Fonte"] = "ESTACAO"
                dfs.append(out)

            except: pass
        
        if not dfs: return pd.DataFrame()
        return pd.concat(dfs, ignore_index=True)

    except Exception:
        return pd.DataFrame()

@st.cache_data(ttl=150, show_spinner=False)
def carregar_todas_frequencias(_client, spreadsheet_id):
    frequencias_map = {}
    try:
        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        
        aba_painel = planilha.worksheet("PAINEL")
        dados_painel = aba_painel.get("B2:G")
        for row in dados_painel:
            if len(row) >= 6:
                estacao, freq = row[0], row[5]
                if estacao and freq:
                    try:
                        f_val = round(float(str(freq).replace(",", ".")), 3)
                        if f_val not in frequencias_map:
                            frequencias_map[f_val] = estacao
                    except: pass
        
        aba_abord = planilha.worksheet("Abordagem")
        dados_abord = aba_abord.get("I2:M")
        for row in dados_abord:
            if len(row) >= 5:
                regiao, freq = row[0], row[4]
                if regiao and freq:
                    try:
                        f_val = round(float(str(freq).replace(",", ".")), 3)
                        if f_val not in frequencias_map:
                            frequencias_map[f_val] = regiao
                    except: pass
    except: pass
    return frequencias_map

# ===================== FUNÇÕES DE ESCRITA =====================

def atualizar_campos_na_aba_mae(_client, spreadsheet_id, estacao_raw, id_ocorrencia, novos_valores: Dict[str, str]) -> str:
    try:
        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        aba_nome = estacao_raw
        try:
            aba = planilha.worksheet(aba_nome)
        except:
            return f"ERRO: Aba '{aba_nome}' não encontrada na planilha."

        header = aba.row_values(1)
        cell = aba.find(str(id_ocorrencia), in_column=1)
        if not cell: return f"ERRO: ID {id_ocorrencia} não encontrado."
        
        def find_col(*checks):
            for idx, name in enumerate(header, start=1):
                s = (name or "").strip().lower()
                for p in checks:
                    if p(s): return idx
            return None

        cols_idx = {
            "Situação": find_col(lambda s: s == "situação" or s == "situacao"),
            "Identificação": find_col(lambda s: "identificação" in s),
            "Autorizado?": find_col(lambda s: "autorizado" in s),
            "UTE?": find_col(lambda s: "ute" in s),
            "Processo SEI UTE": find_col(lambda s: "processo" in s),
            "Ocorrência (observações)": find_col(lambda s: "ocorrência" in s),
            "Alguém mais ciente?": find_col(lambda s: "ciente" in s),
            "Interferente?": find_col(lambda s: "interferente" in s)
        }

        updates = []
        for key, val in novos_valores.items():
            if key in cols_idx and cols_idx[key]:
                updates.append((cell.row, cols_idx[key], val))

        for r, c, v in updates:
            aba.update_cell(r, c, v)

        return f"Atualizado na aba '{aba.title}'."
    except Exception as e:
        return f"ERRO ao atualizar: {e}"

def atualizar_campos_abordagem_por_id(_client, spreadsheet_id, id_h: str, novos_valores: Dict[str, str]) -> str:
    try:
        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        aba = planilha.worksheet("Abordagem")
        cell = aba.find(str(id_h), in_column=_col_to_index("H"))
        if not cell: return "Registro não encontrado."
        
        col_map = {
            "Identificação": "P", "Autorizado?": "Q", "UTE?": "R",
            "Processo SEI UTE": "S", "Ocorrência (observações)": "T",
            "Alguém mais ciente?": "U", "Interferente?": "V", "Situação": "W"
        }
        
        for k, v in novos_valores.items():
            if k in col_map:
                aba.update_cell(cell.row, _col_to_index(col_map[k]), v)
        return "Alterações salvas na 'Abordagem'."
    except Exception as e:
        return f"Erro: {e}"

def inserir_emissao_I_W(_client, spreadsheet_id, dados_formulario: Dict[str, str]) -> bool:
    try:
        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        aba = planilha.worksheet("Abordagem")
        row = _first_row_where_col_empty(aba, "M", start_row=2)
        next_id = _next_sequential_id(aba, col_letter="H", start_row=2)

        dia = dados_formulario.get("Dia")
        if hasattr(dia, "strftime"): dia = dia.strftime("%d/%m/%y")
        
        hora = dados_formulario.get("Hora")
        if hasattr(hora, "strftime"): hora = hora.strftime("%H:%M")
        
        vals = [
            dados_formulario.get("Local/Região", "Abordagem"),
            dados_formulario.get("Fiscal", ""),
            dia, hora,
            float(dados_formulario.get("Frequência em MHz", 0)),
            float(dados_formulario.get("Largura em kHz", 0)),
            dados_formulario.get("Faixa de Frequência", ""),
            dados_formulario.get("Identificação",""),
            dados_formulario.get("Autorizado? (Q)", ""),
            "Sim" if dados_formulario.get("UTE?") else "Não",
            dados_formulario.get("Processo SEI ou Ato UTE", ""),
            f"{dados_formulario.get('Observações/Detalhes/Contatos','')} - {dados_formulario.get('Responsável pela emissão','')}",
            "", 
            dados_formulario.get("Interferente?",""),
            dados_formulario.get("Situação", "Pendente"),
        ]

        aba.update(f"H{row}", [[str(next_id)]], value_input_option="RAW")
        aba.update(f"I{row}:W{row}", [vals], value_input_option="RAW")
        return True
    except Exception as e:
        st.error(f"Erro inserção: {e}")
        return False

def inserir_bsr_erb(_client, spreadsheet_id, tipo, regiao, lat, lon) -> str:
    try:
        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        aba = planilha.worksheet("Abordagem")
        row = _first_empty_row_in_block(aba, "X", "AC")
        
        coords = [[lat or "", lon or ""]]
        
        if tipo == "BSR/Jammer":
            aba.update(f"X{row}:Y{row}", [["1", regiao]], value_input_option="USER_ENTERED")
        else:
            aba.update(f"Z{row}:AA{row}", [["1", regiao]], value_input_option="USER_ENTERED")
        
        aba.update(f"AB{row}:AC{row}", coords, value_input_option="USER_ENTERED")
        return f"'{tipo}' incluído com sucesso."
    except Exception as e:
        return f"ERRO: {e}"

def inserir_equipamento_tt(_client, spreadsheet_id, dados_tt: Dict[str, str]) -> str:
    """Grava dinamicamente seguindo a ordem exata das colunas AD1:AN1 da aba Abordagem."""
    try:
        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        aba = planilha.worksheet("Abordagem")

        dia = dados_tt.get("Data")
        if hasattr(dia, "strftime"):
            dia = dia.strftime("%d/%m/%y")

        hora = dados_tt.get("Hora")
        if hasattr(hora, "strftime"):
            hora = hora.strftime("%H:%M")

        qtde_val = dados_tt.get("Qtde", 0)
        try:
            qtde_num = int(qtde_val)
        except Exception:
            qtde_num = str(qtde_val).strip()

        mapa_valores = {
            "Entidade": str(dados_tt.get("Entidade", "")).strip(),
            "País": str(dados_tt.get("País", "")).strip(),
            "Data": str(dia or "").strip(),
            "Hora": str(hora or "").strip(),
            "Contato": str(dados_tt.get("Contato", "")).strip(),
            "Equipamento": str(dados_tt.get("Equipamento", "")).strip(),
            "Freq": str(dados_tt.get("Freq", "")).strip(),
            "Banda_kHz": str(dados_tt.get("Banda_kHz", "")).strip(),
            "UTE?": str(dados_tt.get("UTE?", "")).strip(),
            "Qtde": qtde_num,
            "Etiqueta": str(dados_tt.get("Etiqueta", "")).strip(),
            "Num_Etiqueta": str(dados_tt.get("Num_Etiqueta", "")).strip()
        }

        # Lê cabeçalhos reais de AD1:AO1 para respeitar exatamente a ordem das colunas da planilha
        hdr_raw = aba.get("AD1:AO1")
        headers = [str(c).strip() for c in hdr_raw[0]] if (hdr_raw and hdr_raw[0]) else []
        while headers and headers[-1] == "":
            headers.pop()
        if not headers:
            headers = list(COLS_PADRAO_TT)

        chaves_cols = [_classificar_coluna_tt(h) for h in headers]
        n_cols = len(chaves_cols)
        end_col_letter = _index_to_col(30 + n_cols - 1)  # AD é coluna 30

        novo_reg = [mapa_valores.get(chave, "") for chave in chaves_cols]

        # Verifica registro idêntico (ignorando Data e Hora)
        existentes = aba.get(f"AD2:{end_col_letter}")
        if existentes:
            idxs_comparar = [i for i, k in enumerate(chaves_cols) if k not in ("Data", "Hora")]
            novo_norm = [_normalize_text(str(novo_reg[i])) for i in idxs_comparar]
            for r in existentes:
                r_padded = [(r[i] if i < len(r) else "") for i in range(n_cols)]
                r_norm = [_normalize_text(str(r_padded[i])) for i in idxs_comparar]
                if r_norm == novo_norm:
                    return "DUPLICADO"

        row = _first_empty_row_in_block(aba, "AD", end_col_letter)
        aba.update(f"AD{row}:{end_col_letter}{row}", [novo_reg], value_input_option="RAW")
        return "OK"
    except Exception as e:
        return f"ERRO: {e}"
        
@st.cache_data(ttl=3600, show_spinner=False)
def carregar_opcoes_identificacao(_client, spreadsheet_id):
    """Tenta carregar opções de qualquer aba de estação disponível"""
    try:
        planilha = abrir_planilha_selecionada(_client, spreadsheet_id)
        todas = planilha.worksheets()
        
        aba_alvo = None
        for ws in todas:
            if ws.title not in ABAS_SISTEMA:
                aba_alvo = ws
                break
        
        if aba_alvo:
            return [i[0] for i in aba_alvo.get('AC2:AC7') if i]
        return ["Opções não encontradas"]
    except:
        return ["Opção genérica (erro leitura)"]

def _buscar_por_texto_livre(client, spreadsheet_id, termos: str, abas: List[str]) -> pd.DataFrame:
    planilha = abrir_planilha_selecionada(client, spreadsheet_id)
    resultados = []
    termos_norm = _normalize_text(termos)

    for nome in abas:
        try:
            aba = planilha.worksheet(nome)
            all_vals = aba.get_all_values()
            if not all_vals: continue
            
            if nome == "Abordagem":
                # 1. Bloco de Emissões da Abordagem (H a W -> índices 7 a 22)
                header_em = all_vals[0][7:23]
                rows_em = [r[7:23] + [""] * max(0, 16 - len(r[7:23])) for r in all_vals[1:] if len(r) > 7 and any(str(c).strip() for c in r[7:23])]
                if rows_em and header_em:
                    df_em = pd.DataFrame(rows_em, columns=header_em)
                    df_em = df_em.rename(columns={
                        "Estação": "Local",
                        "Ocorrência (obsevações)": "Ocorrência (observações)"
                    })
                    df_em.insert(0, "Aba/Origem", "Abordagem (Emissão)")
                    df_em["Fonte"] = "BUSCA_EMISSAO"
                    
                    comb_em = df_em.fillna("").astype(str).agg(" ".join, axis=1)
                    mask_em = comb_em.apply(lambda x: termos_norm in _normalize_text(x))
                    achados_em = df_em[mask_em].copy()
                    if not achados_em.empty:
                        resultados.append(achados_em)

               # 2. Bloco de Equipamentos Etiquetados T&T (AD em diante -> dinâmico AD:AO)
                if len(all_vals[0]) >= 30:
                    header_tt_raw = [str(c).strip() for c in all_vals[0][29:41]]
                    while header_tt_raw and header_tt_raw[-1] == "":
                        header_tt_raw.pop()
                    if header_tt_raw:
                        n_tt = len(header_tt_raw)
                        col_num_etiq = next((h for h in header_tt_raw if _classificar_coluna_tt(h) == "Num_Etiqueta"), None)
                        
                        rows_tt = []
                        for r in all_vals[1:]:
                            if len(r) > 29:
                                fatia = r[29:29 + n_tt]
                                if any(str(c).strip() != "" for c in fatia):
                                    rows_tt.append(fatia + [""] * max(0, n_tt - len(fatia)))
                        
                        if rows_tt:
                            df_tt = pd.DataFrame(rows_tt, columns=header_tt_raw)
                            df_tt.insert(0, "Aba/Origem", "Abordagem (T&T)")
                            df_tt["Fonte"] = "BUSCA_TT"
                            
                            comb_tt = df_tt.fillna("").astype(str).agg(" ".join, axis=1)
                            mask_texto = comb_tt.apply(lambda x: termos_norm in _normalize_text(x))
                            if col_num_etiq:
                                mask_faixa = df_tt[col_num_etiq].apply(lambda x: _match_etiqueta_faixa(termos, x))
                                mask_final = mask_texto | mask_faixa
                            else:
                                mask_final = mask_texto
                            
                            achados_tt = df_tt[mask_final].copy()
                            if not achados_tt.empty:
                                resultados.append(achados_tt)
            else:
                df = pd.DataFrame(all_vals[1:], columns=all_vals[0])
                df = df.iloc[:, ~df.columns.duplicated()]
                df.insert(0, "Aba/Origem", nome)
                df["Fonte"] = "BUSCA_EMISSAO"
                
                comb = df.fillna("").astype(str).agg(" ".join, axis=1)
                mask = comb.apply(lambda x: termos_norm in _normalize_text(x))
                
                achados = df[mask].copy()
                if not achados.empty:
                    resultados.append(achados)
        except: continue

    if not resultados: return pd.DataFrame()
    return pd.concat(resultados, ignore_index=True).fillna("")

def _get_tt_val(row: pd.Series, chave_alvo: str) -> str:
    """Recupera o valor de um campo T&T independentemente do nome exato do cabeçalho."""
    for c in row.index:
        if c in ("Aba/Origem", "Fonte"):
            continue
        if _classificar_coluna_tt(c) == chave_alvo:
            v = str(row.get(c, "")).strip()
            if v != "":
                return v
    return ""

def render_ocorrencia_readonly(row: pd.Series, key_prefix: str):
    """Renderiza os dados de uma linha (Emissão ou Equipamento T&T)"""
    if row.get("Fonte") == "BUSCA_TT":
        hora_tt_val = _get_tt_val(row, "Hora")
        c1, c2 = st.columns(2)
        with c1:
            st.text_input("Entidade", value=_get_tt_val(row, "Entidade"), disabled=True, key=f"{key_prefix}_ent")
            st.text_input("País", value=_get_tt_val(row, "País"), disabled=True, key=f"{key_prefix}_pais")
            st.text_input("Data", value=_get_tt_val(row, "Data"), disabled=True, key=f"{key_prefix}_dt_tt")
            if hora_tt_val:
                st.text_input("Hora (HH:mm)", value=hora_tt_val, disabled=True, key=f"{key_prefix}_hr_tt")
            st.text_input("Contato (Nome - Telefone)", value=_get_tt_val(row, "Contato"), disabled=True, key=f"{key_prefix}_cont")
            st.text_input("Equipamento", value=_get_tt_val(row, "Equipamento"), disabled=True, key=f"{key_prefix}_eq")
        with c2:
            freq_tt_val = _get_tt_val(row, "Freq")
            if ";" in freq_tt_val:
                st.text_area("Frequências (MHz)", value=freq_tt_val, height=70, disabled=True, key=f"{key_prefix}_frq_tt")
            else:
                st.text_input("Frequência (MHz)", value=freq_tt_val, disabled=True, key=f"{key_prefix}_frq_tt")
            larg_tt_val = _get_tt_val(row, "Banda_kHz")
            if larg_tt_val:
                st.text_input("Largura (kHz)", value=larg_tt_val, disabled=True, key=f"{key_prefix}_bw_tt")
            st.text_input("Possui UTE?", value=_get_tt_val(row, "UTE?"), disabled=True, key=f"{key_prefix}_ute_tt")
            st.text_input("Quantidade", value=_get_tt_val(row, "Qtde"), disabled=True, key=f"{key_prefix}_qtd")
            st.text_input("Etiqueta", value=_get_tt_val(row, "Etiqueta"), disabled=True, key=f"{key_prefix}_etiq")
            st.text_input("Número ou Faixa", value=_get_tt_val(row, "Num_Etiqueta"), disabled=True, key=f"{key_prefix}_num_etiq")
        st.caption(f"Fonte: Equipamentos Etiquetados (T&T) | Aba Origem: {row.get('Aba/Origem', 'Abordagem')}")
        return

    c1, c2 = st.columns(2)
    
    data_val = row.get("Data", row.get("Dia", ""))
    hora_val = row.get("HH:mm", row.get("Hora", ""))
    freq_val = row.get("Frequência (MHz)", row.get("Frequência", ""))
    bw_val   = row.get("Largura (kHz)", row.get("BW", ""))
    
    with c1:
        st.text_input("ID", value=str(row.get("ID", "")), disabled=True, key=f"{key_prefix}_id")
        st.text_input("Local/Estação", value=str(row.get("Local", row.get("Local/Região", row.get("Estação", row.get("Aba/Origem", ""))))), disabled=True, key=f"{key_prefix}_loc")
        st.text_input("Fiscal", value=str(row.get("Fiscal", "")), disabled=True, key=f"{key_prefix}_fisc")
        st.text_input("Data da identificação", value=str(data_val), disabled=True, key=f"{key_prefix}_dt")
        st.text_input("Hora (HH:mm)", value=str(hora_val), disabled=True, key=f"{key_prefix}_hr")
        st.text_input("Frequência (MHz)", value=str(freq_val), disabled=True, key=f"{key_prefix}_frq")

    with c2:
        st.text_input("Largura (kHz)", value=str(bw_val), disabled=True, key=f"{key_prefix}_bw")
        st.text_input("Faixa de Frequência", value=str(row.get("Faixa de Frequência Envolvida", "")), disabled=True, key=f"{key_prefix}_faixa")
        st.text_input("Identificação", value=str(row.get("Identificação", "")), disabled=True, key=f"{key_prefix}_ident")
        st.text_input("Autorizado?", value=str(row.get("Autorizado?", "")), disabled=True, key=f"{key_prefix}_autz")
        st.text_input("Processo SEI UTE", value=str(row.get("Processo SEI UTE", row.get("Processo SEI", ""))), disabled=True, key=f"{key_prefix}_sei")
        st.text_input("Situação", value=str(row.get("Situação", "")), disabled=True, key=f"{key_prefix}_sit")

    st.text_input("Alguém mais ciente?", value=str(row.get("Alguém mais ciente?", "")), disabled=True, key=f"{key_prefix}_cient")
    st.text_area("Ocorrência (observações)", value=str(row.get("Ocorrência (observações)", row.get("Ocorrência (obsevações)", ""))), disabled=True, key=f"{key_prefix}_obs")
    st.caption(f"Fonte: {row.get('Fonte', 'N/A')} | Aba Origem: {row.get('Aba/Origem', 'N/A')}")

# ========================= TELAS =========================

def botao_voltar(label="⬅️ Voltar ao Menu", key=None):
    left, center, right = st.columns([2, 2, 2])
    with center:
        return st.button(label, use_container_width=True, key=key)

def tela_selecao_evento(client):
    st.markdown(
        """
        <style>
            div[data-testid="stImage"] { display: flex; justify-content: center; }
            div[data-testid="stImage"] > img { width: 170px !important; }
        </style>
        """, 
        unsafe_allow_html=True
    )

    _, col_cent, _ = st.columns([1, 2, 1])
    
    with col_cent:
        img_b64 = _img_b64("anatel.png")
        if img_b64:
            st.markdown(
                f"""
                <div style="display: flex; justify-content: center;">
                    <img src="data:image/png;base64,{img_b64}" width="170">
                </div>
                """,
                unsafe_allow_html=True
            )
        
        st.markdown(f"<h3 style='text-align: center; color: #14337b;'>{TITULO_PRINCIPAL}</h3>", unsafe_allow_html=True)
        st.markdown("<p style='text-align: center;'>Selecione o evento para carregar a base de dados:</p>", unsafe_allow_html=True)
        
        eventos_dict = buscar_planilhas(client)
        
        if not eventos_dict:
            st.error("Nenhuma planilha de 'Monitoração' encontrada.")
            return

        opcoes = list(eventos_dict.keys())
        
        def ao_selecionar():
            selecao = st.session_state.get("key_selecao_evento")
            if selecao:
                st.session_state['evento_nome'] = selecao
                st.session_state['spreadsheet_id'] = eventos_dict[selecao]
                st.session_state['view'] = 'main_menu'

        st.selectbox(
            "Eventos Disponíveis:", 
            opcoes, 
            index=None, 
            placeholder="Selecione...",
            key="key_selecao_evento",
            on_change=ao_selecionar
        )

def tela_menu_principal(client, spread_id):
    render_header(show_logout=True)

    with st.spinner("Carregando base de dados..."):
        df_painel = carregar_pendencias_painel_mapeadas(client, spread_id)
        df_abord  = carregar_pendencias_abordagem_pendentes(client, spread_id)
        df_estac  = carregar_pendencias_todas_estacoes(client, spread_id)
        link_mapa = get_city_map_url(client, spread_id)
    
    count_painel = len(df_painel) if df_painel is not None else 0
    count_abord = len(df_abord) if df_abord is not None else 0
    count_estac = len(df_estac) if df_estac is not None else 0
    total = count_painel + count_abord + count_estac

    label_tratar = f"**📝 TRATAR** emissões pendentes ({total})"
    
    _, button_col, _ = st.columns([1, 2, 1])
    
    with button_col:
        st.markdown('<div id="marker-vermelho"></div>', unsafe_allow_html=True)
        
        if st.button("🏷️ **REGISTRAR** Equipamento (T&T)", use_container_width=True, key="btn_tt"):
            st.session_state.view = 'tt'; st.rerun()

        if st.button("**📋 INSERIR** emissão verificada em campo", use_container_width=True, key="btn_inserir"):
            st.session_state.view = 'inserir'; st.rerun()
            
        if st.button(label_tratar, use_container_width=True, key="btn_consultar"):
            st.session_state.view = 'consultar'; st.rerun()
            
        if st.button("**📵 REGISTRAR** Jammer ou ERB Fake", use_container_width=True, key="btn_bsr"):
            st.session_state.view = 'bsr_erb'; st.rerun()
            
        if st.button("**🔎 PESQUISAR** Emissões e Etiquetas", use_container_width=True, key="btn_buscar"):
            st.session_state.view = 'busca'; st.rerun()
            
        if st.button("🗒️ **CONSULTAR** Atos de UTE", use_container_width=True, key="btn_ute"):
            st.session_state.view = 'tabela_ute'; st.rerun()
        
        st.link_button("🗺️ **Mapa da Região/Evento**", link_mapa, use_container_width=True)
        st.link_button("🌍 **Tradutor de Texto/Voz**", "https://translate.google.com/?sl=auto&tl=pt&op=translate", use_container_width=True)

def tela_consultar(client, spread_id):
    render_header()
    st.markdown('<div class="info-green">Consulte as emissões pendentes de identificação.</div>', unsafe_allow_html=True)

    df_p = carregar_pendencias_painel_mapeadas(client, spread_id)
    df_a = carregar_pendencias_abordagem_pendentes(client, spread_id)
    df_e = carregar_pendencias_todas_estacoes(client, spread_id)
    
    dfs = [d for d in [df_p, df_a, df_e] if not d.empty]
    df_pend = pd.concat(dfs, ignore_index=True) if dfs else pd.DataFrame()

    if not df_pend.empty:
        opcoes = [f"{r['Local']} | {r['Data']} | {r['Frequência (MHz)']} MHz | {r.get('Ocorrência (observações)','')} | {r['ID']}" for _, r in df_pend.iterrows()]
        selecionado = st.selectbox("Selecione a emissão:", options=opcoes, index=None, placeholder="Escolha uma pendência...")

        if selecionado:
            idx = opcoes.index(selecionado)
            reg = df_pend.iloc[idx]
            
            st.markdown("#### Editar ocorrência")
            with st.form("form_editar_pendente"):
                c1, c2 = st.columns(2)
                
                with c1:
                    st.text_input("ID", value=str(reg.get("ID","")), disabled=True)
                    st.text_input("Estação utilizada", value=str(reg.get("Local","")), disabled=True)
                    st.text_input("Fiscal", value=str(reg.get("Fiscal","")), disabled=True)
                    st.text_input("Data da identificação", value=str(reg.get("Data","")), disabled=True)
                    st.text_input("HH:mm", value=str(reg.get("HH:mm","") or reg.get("Hora","")), disabled=True)
                    st.text_input("Frequência (MHz)", value=str(reg.get("Frequência (MHz)","")), disabled=True)
                    st.text_input("Largura (kHz)", value=str(reg.get("Largura (kHz)","")), disabled=True)
                    st.text_input("Faixa de Frequência Envolvida", value=str(reg.get("Faixa de Frequência Envolvida","")), disabled=True)

                with c2:
                    ident_v = str(reg.get("Identificação",""))
                    ident_edit = st.selectbox(f"Identificação {OBRIG}", IDENT_OPCOES, index=IDENT_OPCOES.index(ident_v) if ident_v in IDENT_OPCOES else 0)
                    
                    autz_v = str(reg.get("Autorizado?",""))
                    autz_opts = ["Sim", "Não", "Não licenciável"]
                    autz_edit = st.selectbox(f"Autorizado? {OBRIG}", autz_opts, index=autz_opts.index(autz_v) if autz_v in autz_opts else 2)
                    
                    ute_check = st.checkbox("UTE?", value=(str(reg.get("UTE?","")).lower() in ["sim","true","1","ok"]))
                    proc_edit = st.text_input("Processo SEI UTE (ou Ato UTE)", value=str(reg.get("Processo SEI UTE","")))
                    
                    obs_edit  = st.text_area("Ocorrência (observações)", value=str(reg.get("Ocorrência (observações)","")))
                    
                    cient_edit = st.text_input("Alguém mais ciente?", value=str(reg.get("Alguém mais ciente?","")))

                    interf_v = str(reg.get("Interferente?",""))
                    interf_opts = ["Sim", "Não", "Indefinido"]
                    interf_edit = st.selectbox(f"Interferente? {OBRIG}", interf_opts, index=interf_opts.index(interf_v) if interf_v in interf_opts else 2)
                    
                    situ_v = str(reg.get("Situação","Pendente"))
                    situ_opts = ["Pendente", "Concluído"]
                    situ_edit = st.selectbox(f"Situação {OBRIG}", situ_opts, index=situ_opts.index(situ_v) if situ_v in situ_opts else 0)

                if st.form_submit_button("Salvar alterações", use_container_width=True):
                    erros = []
                    if not ident_edit: erros.append("Identificação")
                    if ute_check and not proc_edit: erros.append("Processo SEI (UTE)")
                    
                    if erros: st.error("Faltam dados: " + ", ".join(erros))
                    else:
                        pac = {
                            "Identificação": ident_edit, "Autorizado?": autz_edit, 
                            "UTE?": "Sim" if ute_check else "Não", "Processo SEI UTE": proc_edit,
                            "Ocorrência (observações)": obs_edit, 
                            "Alguém mais ciente?": cient_edit,
                            "Interferente?": interf_edit, "Situação": situ_edit
                        }
                        if reg["Fonte"] == "PAINEL" or reg["Fonte"] == "ESTACAO":
                            res = atualizar_campos_na_aba_mae(client, spread_id, str(reg["EstacaoRaw"]), str(reg["ID"]), pac)
                        else:
                            res = atualizar_campos_abordagem_por_id(client, spread_id, str(reg["ID"]), pac)
                        
                        st.success(res)
    else:
        st.success("✔️ Nenhuma pendência encontrada.")

    if botao_voltar(): st.session_state.view = 'main_menu'; st.rerun()

def tela_inserir(client, spread_id):
    render_header()

    st.markdown("""
    <style>
    div[data-testid="stNumberInput"] button { display: none !important; }
    
    .stButton > button {
        background: linear-gradient(to bottom, #14337b, #4464A7) !important;
        border: 3.4px solid #54515c !important;
        border-radius: 8px !important;
        color: white !important;
        font-weight: 600 !important;
        height: 3.8em !important;
        transition: all 0.2s ease-in-out !important;
    }
    
    .stButton > button:hover {
        background: linear-gradient(to bottom, #9ccc65, #AED581) !important;
        border-color: #7cb342 !important;
        color: white !important;
    }
    </style>
    """, unsafe_allow_html=True)

    def check_freq_callback():
        f_digitada = st.session_state.freq_input_key
        if f_digitada is not None and f_digitada > 0:
            st.session_state.aba_conflito = verificar_frequencia_global(client, spread_id, f_digitada)
        else:
            st.session_state.aba_conflito = None
        st.session_state.insert_success = None

    if "aba_conflito" not in st.session_state: st.session_state.aba_conflito = None
    if "insert_success" not in st.session_state: st.session_state.insert_success = None

    idents = carregar_opcoes_identificacao(client, spread_id)
    dados_prev = st.session_state.get('dados_para_salvar', {})

    with st.container(border=True):
        col1, col2 = st.columns(2)
        
        fuso_evento = obter_fuso_horario_evento(client, spread_id)
        
        val_dia = dados_prev.get('Dia', datetime.now(ZoneInfo(fuso_evento)).date())
        val_hora = dados_prev.get('Hora', datetime.now(ZoneInfo(fuso_evento)).time())
        
        dia = col1.date_input(f"Data {OBRIG}", value=val_dia, format="DD/MM/YYYY")
        hora = col2.time_input(f"Hora {OBRIG}", value=val_hora)
        
        fiscal = st.text_input(f"Fiscal {OBRIG}", value=dados_prev.get('Fiscal', ''))
        local = st.text_input("Local/Região", value=dados_prev.get('Local/Região', ''))
        
        c3, c4 = st.columns(2)
        
        val_freq = dados_prev.get('Frequência em MHz')
        val_freq = float(val_freq) if val_freq else None
        
        val_larg = dados_prev.get('Largura em kHz')
        val_larg = float(val_larg) if val_larg else None
        
        freq = c3.number_input(
            f"Frequência (MHz) {OBRIG}", 
            value=val_freq, 
            format="%.3f",
            key="freq_input_key",
            on_change=check_freq_callback
        )
        
        larg = c4.number_input(
            f"Largura (kHz) {OBRIG}", 
            value=val_larg, 
            format="%.1f"
        )
        
        if st.session_state.aba_conflito:
            st.markdown(
                f"""
                <div style="background-color: #d32f2f; color: white; padding: 12px; border-radius: 8px; 
                            text-align: center; font-weight: bold; margin: 15px 0; border: 2px solid #b71c1c;">
                    ⚠️ AVISO (apenas): Essa frequência consta na Planilha - Aba: {st.session_state.aba_conflito}
                </div>
                """, unsafe_allow_html=True)

        faixa = st.selectbox(f"Faixa relacionada {OBRIG}", FAIXA_OPCOES, index=None, placeholder="Selecione...")
        ident = st.selectbox(f"Identificação {OBRIG}", idents, index=None, placeholder="Selecione...")
        interferente = st.selectbox(f"Interferente? {OBRIG}", ["Sim", "Não", "Indefinido"], index=None, placeholder="Selecione...")
        
        ute = st.checkbox("UTE?", value=dados_prev.get('UTE?', False))
        proc = st.text_input("Processo SEI ou Ato UTE", value=dados_prev.get('Processo SEI ou Ato UTE', ''))
        obs = st.text_area(f"Entidade Resp./Contato/Observações {OBRIG}", value=dados_prev.get('Observações/Detalhes/Contatos', ''))
        
        situacao = st.selectbox(f"Status desta emissão {OBRIG}", ["Pendente", "Concluído"], index=None, placeholder="Selecione o status")

        if st.session_state.insert_success:
            st.success(st.session_state.insert_success)

        if st.button("Registrar Emissão", use_container_width=True):
            erros = []
            if not fiscal: erros.append("Fiscal")
            if not freq or freq <= 0: erros.append("Frequência")
            if not situacao: erros.append("Status")
            
            if erros: 
                st.error("Preencha os campos obrigatórios.")
                st.session_state.insert_success = None
            else:
                dados_submit = {
                    'Dia': dia, 'Hora': hora, 'Fiscal': fiscal, 'Local/Região': local,
                    'Frequência em MHz': freq, 
                    'Largura em kHz': larg if larg is not None else 0.0,
                    'Faixa de Frequência': faixa,
                    'Identificação': ident, 'UTE?': ute, 'Processo SEI ou Ato UTE': proc,
                    'Observações/Detalhes/Contatos': obs, 'Situação': situacao,
                    'Autorizado? (Q)': 'Indefinido', 'Interferente?': interferente
                }
                if inserir_emissao_I_W(client, spread_id, dados_submit):
                    st.session_state.insert_success = "Emissão inserida com sucesso. Caso queira continuar inserindo emissões desta entidade, basta alterar os dados específicos e clicar em Registrar Emissão."
                    st.session_state.aba_conflito = None
                    st.rerun()

    if botao_voltar(): 
        st.session_state.insert_success = None
        st.session_state.view = 'main_menu'
        st.rerun()

def tela_bsr_erb(client, spread_id):
    render_header()
    
    st.markdown('<div id="marker-bsr-erb-form"></div>', unsafe_allow_html=True)
    
    with st.container(border=True):
        st.markdown("##### Registrar Jammer ou ERB Fake")
        
        with st.form("form_bsr"):
            tipo = st.radio(f"Tipo {OBRIG}", ('BSR/Jammer', 'ERB Fake'))
            regiao = st.text_input(f"Local {OBRIG}")
            
            c1, c2 = st.columns(2)
            lat = c1.text_input("Latitude (-N.NNNNNN)")
            lon = c2.text_input("Longitude (-N.NNNNNN)")
            
            submitted = st.form_submit_button("Registrar", use_container_width=True)
            
            if submitted:
                if not regiao:
                    st.error("O campo 'Local' é obrigatório.")
                elif not _valid_neg_coord(lat) or not _valid_neg_coord(lon):
                    st.error("Coordenadas inválidas. Use o formato -N.NNNNNN.")
                else:
                    res = inserir_bsr_erb(client, spread_id, tipo, regiao, lat, lon)
                    st.success(res)

    if botao_voltar(key="voltar_bsr"):
        st.session_state.view = 'main_menu'
        st.rerun()

def tela_tt(client, spread_id):
    render_header()

    st.markdown("""
    <style>
    div[data-testid="stNumberInput"] button { display: none !important; }
    div.st-key-btn_add_canal button {
        height: 2.4em !important;
        min-height: 2.4em !important;
        font-size: 0.88em !important;
        border-width: 2px !important;
        background: linear-gradient(to bottom, #2e7d32, #43a047) !important;
        border-color: #1b5e20 !important;
        margin-top: -6px !important;
        margin-bottom: 10px !important;
    }
    div.st-key-btn_rem_canal button {
        height: 2.4em !important;
        min-height: 2.4em !important;
        font-size: 0.88em !important;
        border-width: 2px !important;
        background: linear-gradient(to bottom, #616161, #757575) !important;
        border-color: #424242 !important;
        margin-top: -6px !important;
        margin-bottom: 10px !important;
    }
    </style>
    """, unsafe_allow_html=True)

    # Limpa os campos de numeração ANTES da renderização dos widgets após um cadastro bem-sucedido
    if st.session_state.get("tt_limpar_numeracao", False):
        st.session_state["tt_etiq_unica"] = ""
        st.session_state["tt_etiq_ini"] = ""
        st.session_state["tt_etiq_fim"] = ""
        st.session_state["tt_last_etiq_seed"] = None
        st.session_state["tt_limpar_numeracao"] = False

    if "tt_success" not in st.session_state:
        st.session_state.tt_success = None
    if "tt_duplicado" not in st.session_state:
        st.session_state.tt_duplicado = False
    if "tt_num_canais" not in st.session_state:
        st.session_state["tt_num_canais"] = 1
    if "tt_conflitos_freq" not in st.session_state:
        st.session_state["tt_conflitos_freq"] = []
    if "tt_alertas_ute" not in st.session_state:
        st.session_state["tt_alertas_ute"] = []

    def check_freq_tt_callback():
        n_c = st.session_state.get("tt_num_canais", 1)
        freqs_atuais = [st.session_state.get(f"tt_freq_{i}", "") for i in range(n_c)]
        largura_atual = st.session_state.get("tt_largura", "")
        st.session_state["tt_conflitos_freq"] = verificar_conflito_frequencia_tt(
            client, spread_id, freqs_atuais, largura_atual
        )
        st.session_state["tt_alertas_ute"] = verificar_frequencia_ute_tt(
            client, spread_id, freqs_atuais, largura_atual
        )
        st.session_state.tt_success = None

    fuso_evento = obter_fuso_horario_evento(client, spread_id)
    lista_paises = obter_lista_paises()

    # Detecta dinamicamente se a planilha selecionada possui coluna Hora no bloco T&T
    headers_tt, _ = carregar_registros_tt(client, spread_id)
    tem_coluna_hora = any(_classificar_coluna_tt(h) == "Hora" for h in headers_tt)

    with st.container(border=True):
        st.markdown("##### 🏷️ Registrar Equipamento Etiquetado (T&T)")

        # Linha 1: Entidade | País (Colunas AD | AE)
        c1, c2 = st.columns(2)
        entidade = c1.text_input(f"Entidade {OBRIG}")
        pais = c2.selectbox(
            f"País {OBRIG}",
            options=lista_paises,
            index=None,
            placeholder="Selecione o país..."
        )

        # Linha 2: Data | Hora + Contato (Colunas AF | AG | AH)
        hora_tt = None
        if tem_coluna_hora:
            c3, c4 = st.columns(2)
            dia_tt = c3.date_input(
                f"Data (DD/MM/AA) {OBRIG}",
                value=datetime.now(ZoneInfo(fuso_evento)).date(),
                format="DD/MM/YYYY"
            )
            hora_tt = c4.time_input(
                f"Hora {OBRIG}",
                value=datetime.now(ZoneInfo(fuso_evento)).time()
            )
            contato = st.text_input(f"Contato (Nome - Telefone) {OBRIG}")
        else:
            c3, c4 = st.columns(2)
            dia_tt = c3.date_input(
                f"Data (DD/MM/AA) {OBRIG}",
                value=datetime.now(ZoneInfo(fuso_evento)).date(),
                format="DD/MM/YYYY"
            )
            contato = c4.text_input(f"Contato (Nome - Telefone) {OBRIG}")

        # Linha 3: Equipamento | Frequência Canal 1 (Colunas AI | AJ)
        n_canais = st.session_state["tt_num_canais"]
        c5, c6 = st.columns(2)
        equipamento = c5.selectbox(
            f"Equipamento {OBRIG}",
            options=EQUIP_TT_OPCOES,
            index=None,
            placeholder="Selecione..."
        )
        label_canal_1 = (
            f"Canal 1 (MHz) - NNN,NNN {OBRIG}"
            if n_canais > 1
            else f"Frequência (MHz) - NNN,NNN {OBRIG}"
        )
        freq_c1 = c6.text_input(
            label_canal_1,
            key="tt_freq_0",
            on_change=check_freq_tt_callback
        )

        # Canais adicionais (Canal 2 em diante)
        freqs_digitadas = [freq_c1]
        if n_canais > 1:
            for idx_c in range(1, n_canais, 2):
                col_a, col_b = st.columns(2)
                fa = col_a.text_input(
                    f"Canal {idx_c + 1} (MHz) - NNN,NNN {OBRIG}",
                    key=f"tt_freq_{idx_c}",
                    on_change=check_freq_tt_callback
                )
                freqs_digitadas.append(fa)
                if idx_c + 1 < n_canais:
                    fb = col_b.text_input(
                        f"Canal {idx_c + 2} (MHz) - NNN,NNN {OBRIG}",
                        key=f"tt_freq_{idx_c + 1}",
                        on_change=check_freq_tt_callback
                    )
                    freqs_digitadas.append(fb)

       # Botões compactos para adicionar / remover canais
        if n_canais > 1:
            b_add, b_rem = st.columns(2)
            if b_add.button("➕ Adicionar canal", key="btn_add_canal", use_container_width=True):
                st.session_state["tt_num_canais"] += 1
                st.rerun()
            if b_rem.button("➖ Remover último canal", key="btn_rem_canal", use_container_width=True):
                ultimo_idx = st.session_state["tt_num_canais"] - 1
                st.session_state.pop(f"tt_freq_{ultimo_idx}", None)
                st.session_state["tt_num_canais"] -= 1
                freqs_restantes = [st.session_state.get(f"tt_freq_{i}", "") for i in range(st.session_state["tt_num_canais"])]
                largura_atual = st.session_state.get("tt_largura", "")
                st.session_state["tt_conflitos_freq"] = verificar_conflito_frequencia_tt(
                    client, spread_id, freqs_restantes, largura_atual
                )
                st.session_state["tt_alertas_ute"] = verificar_frequencia_ute_tt(
                    client, spread_id, freqs_restantes, largura_atual
                )
                st.session_state.tt_success = None
                st.rerun()
        else:
            _, b_add = st.columns(2)
            if b_add.button("➕ Adicionar canal", key="btn_add_canal", use_container_width=True):
                st.session_state["tt_num_canais"] += 1
                st.rerun()

        # Alerta vermelho: frequência já cadastrada ou com sobreposição em etiquetas T&T
        conflitos_freq_tt = st.session_state.get("tt_conflitos_freq", [])
        if conflitos_freq_tt:
            linhas_conf = "<br>".join(conflitos_freq_tt)
            st.markdown(
                f"""
                <div style="background-color: #d32f2f; color: #FFFFFF !important; -webkit-text-fill-color: #FFFFFF !important;
                            padding: 12px; border-radius: 8px; text-align: center; font-weight: bold;
                            margin: 8px 0 10px 0; border: 2px solid #b71c1c;">
                    ⚠️ AVISO (apenas): Frequência já cadastrada ou com sobreposição em etiquetas (T&T)!<br>
                    {linhas_conf}
                </div>
                """,
                unsafe_allow_html=True
            )

        # Alerta azul: frequência localizada ou com sobreposição na base UTE
        alertas_ute_tt = st.session_state.get("tt_alertas_ute", [])
        if alertas_ute_tt:
            linhas_ute = "<br>".join(alertas_ute_tt)
            st.markdown(
                f"""
                <div style="background-color: #1565c0; color: #FFFFFF !important; -webkit-text-fill-color: #FFFFFF !important;
                            padding: 12px; border-radius: 8px; text-align: center; font-weight: bold;
                            margin: 8px 0 14px 0; border: 2px solid #0d47a1;">
                    ℹ️ BASE UTE: Frequência encontrada na Tabela UTE!<br>
                    {linhas_ute}
                </div>
                """,
                unsafe_allow_html=True
            )

        # Linha 4: Largura (kHz) | Possui UTE? (Colunas AK | AL)
        c7, c8 = st.columns(2)
        largura_tt = c7.text_input(
            f"Largura (kHz) {OBRIG}",
            key="tt_largura",
            on_change=check_freq_tt_callback
        )
        ute_tt = c8.selectbox(
            f"Possui UTE? {OBRIG}",
            options=["Sim", "Não", "Solicitado, ainda não concluído", "Licenciado (SLP, SLME e outros)"],
            index=None,
            placeholder="Selecione..."
        )

        # Linha 5: Quantidade de equipamentos | Etiqueta (Colunas AM | AN)
        c9, c10 = st.columns(2)
        qtde = c9.number_input(f"Quantidade de equipamentos {OBRIG}", min_value=1, step=1, value=None)
        etiqueta = c10.selectbox(
            f"Etiqueta {OBRIG}",
            options=ETIQUETA_TT_OPCOES,
            index=None,
            placeholder="Selecione..."
        )

        # Linha 6: Número ou Faixa (Coluna AO)
        num_etiqueta_final = ""
        ini_clean, fim_clean = "", ""
        if qtde is not None and qtde > 1:
            c11, c12 = st.columns(2)
            etiq_ini = c11.text_input(
                f"Nº Etiqueta Inicial {OBRIG}",
                key="tt_etiq_ini"
            )
            ini_clean = (etiq_ini or "").strip()
            seed_atual = (ini_clean, int(qtde))
            if st.session_state.get("tt_last_etiq_seed") != seed_atual:
                st.session_state["tt_last_etiq_seed"] = seed_atual
                if ini_clean.isdigit():
                    n_fim = int(ini_clean) + int(qtde) - 1
                    st.session_state["tt_etiq_fim"] = str(n_fim).zfill(len(ini_clean))
                else:
                    st.session_state["tt_etiq_fim"] = ""

            etiq_fim = c12.text_input(
                f"Nº Etiqueta Final {OBRIG}",
                key="tt_etiq_fim"
            )
            fim_clean = (etiq_fim or "").strip()
            if ini_clean and fim_clean:
                num_etiqueta_final = f"{ini_clean} a {fim_clean}"
        else:
            st.session_state["tt_last_etiq_seed"] = None
            c11, _ = st.columns(2)
            etiq_unica = c11.text_input(
                f"Número ou Faixa {OBRIG}",
                key="tt_etiq_unica"
            )
            num_etiqueta_final = (etiq_unica or "").strip()

        # Alerta em tempo real caso o número ou faixa de etiqueta já tenha sido utilizada
        alvo_verificacao = num_etiqueta_final or ini_clean
        conflito_etiq = verificar_conflito_etiqueta(client, spread_id, alvo_verificacao) if alvo_verificacao else None
        if conflito_etiq:
            st.markdown(
                f"""
                <div style="background-color: #d32f2f; color: #FFFFFF !important; -webkit-text-fill-color: #FFFFFF !important;
                            padding: 12px; border-radius: 8px; text-align: center; font-weight: bold;
                            margin: 12px 0; border: 2px solid #b71c1c;">
                    ⚠️ AVISO (apenas): Numeração de etiqueta já utilizada na planilha!<br>
                    Conflito com: {conflito_etiq}
                </div>
                """,
                unsafe_allow_html=True
            )

        # Alerta fundo vermelho e letra branca para registro idêntico
        if st.session_state.tt_duplicado:
            st.markdown(
                """
                <div style="background-color: #d32f2f; color: #FFFFFF !important; -webkit-text-fill-color: #FFFFFF !important;
                            padding: 12px; border-radius: 8px; text-align: center; font-weight: bold;
                            margin: 15px 0; border: 2px solid #b71c1c;">
                    ⚠️ ATENÇÃO: Já existe um registro idêntico cadastrado na planilha!
                </div>
                """,
                unsafe_allow_html=True
            )

        # Mensagem de sucesso persistente
        if st.session_state.tt_success:
            st.success(st.session_state.tt_success)

        if st.button("Registrar Equipamento", use_container_width=True, key="btn_salvar_tt"):
            st.session_state.tt_duplicado = False
            st.session_state.tt_success = None

            freqs_limpas = [(f or "").strip() for f in freqs_digitadas]
            canais_vazios = [i + 1 for i, f in enumerate(freqs_limpas) if not f]
            canais_invalidos = [
                (i + 1, f) for i, f in enumerate(freqs_limpas)
                if f and ("." in f or not re.match(r"^\d+,\d+$", f))
            ]
            largura_str = (largura_tt or "").strip()
            largura_invalida = (
                bool(largura_str) and (
                    "." in largura_str
                    or not re.match(r"^\d+(?:,\d+)?$", largura_str)
                    or float(largura_str.replace(",", ".")) <= 0
                )
            )

            erros = []
            if not entidade or not entidade.strip(): erros.append("Entidade")
            if not pais: erros.append("País")
            if not dia_tt: erros.append("Data")
            if tem_coluna_hora and not hora_tt: erros.append("Hora")
            if not contato or not contato.strip(): erros.append("Contato (Nome - Telefone)")
            if not equipamento: erros.append("Equipamento")
            if canais_vazios:
                if len(freqs_limpas) == 1:
                    erros.append("Frequência (MHz)")
                else:
                    erros.append("Frequência (Canal " + ", ".join(map(str, canais_vazios)) + ")")
            if not largura_str: erros.append("Largura (kHz)")
            if not ute_tt: erros.append("Possui UTE?")
            if qtde is None or qtde <= 0: erros.append("Quantidade de equipamentos")
            if not etiqueta: erros.append("Etiqueta")
            if not num_etiqueta_final: erros.append("Número ou Faixa")

            if erros:
                st.error("Preencha todos os campos obrigatórios: " + ", ".join(erros))
            elif canais_invalidos:
                detalhes_inv = ", ".join([f"Canal {idx} ('{val}')" for idx, val in canais_invalidos])
                st.error(f"A Frequência deve conter apenas números e vírgula (sem ponto), no formato NNN,NNN. Verifique: {detalhes_inv}.")
            elif largura_invalida:
                st.error("A Largura (kHz) deve ser um número maior que zero, usando vírgula para decimais (sem ponto).")
            elif len(set(freqs_limpas)) != len(freqs_limpas):
                st.error("Há frequências repetidas entre os canais informados. Corrija ou remova o canal duplicado.")
            elif qtde is not None and qtde > 1 and ini_clean.isdigit() and fim_clean.isdigit() and int(fim_clean) < int(ini_clean):
                st.error("O Nº da Etiqueta Final não pode ser menor que o Nº da Etiqueta Inicial.")
            else:
                freq_final_str = "; ".join(freqs_limpas)
                dados_tt = {
                    "Entidade": entidade.strip(),
                    "País": pais,
                    "Data": dia_tt,
                    "Hora": hora_tt,
                    "Contato": contato.strip(),
                    "Equipamento": equipamento,
                    "Freq": freq_final_str,
                    "Banda_kHz": largura_str,
                    "UTE?": ute_tt,
                    "Qtde": int(qtde),
                    "Etiqueta": etiqueta,
                    "Num_Etiqueta": num_etiqueta_final
                }
                status = inserir_equipamento_tt(client, spread_id, dados_tt)
                if status == "OK":
                    carregar_registros_tt.clear()
                    st.session_state["tt_limpar_numeracao"] = True
                    st.session_state["tt_conflitos_freq"] = []
                    st.session_state["tt_alertas_ute"] = []
                    st.session_state.tt_success = "Equipamento registrado com sucesso! Caso queira registrar outro equipamento dessa entidade, altere os campos necessários e Registre."
                    st.rerun()
                elif status == "DUPLICADO":
                    st.session_state.tt_duplicado = True
                    st.rerun()
                else:
                    st.error(status)

    if botao_voltar(key="voltar_tt"):
        st.session_state.tt_success = None
        st.session_state.tt_duplicado = False
        st.session_state["tt_conflitos_freq"] = []
        st.session_state["tt_alertas_ute"] = []
        st.session_state["tt_limpar_numeracao"] = True
        st.session_state.pop("tt_largura", None)
        for i in range(st.session_state.get("tt_num_canais", 1)):
            st.session_state.pop(f"tt_freq_{i}", None)
        st.session_state["tt_num_canais"] = 1
        st.session_state.view = 'main_menu'
        st.rerun()
def tela_busca(client, spread_id):
    render_header()
    
    termo = st.text_input("Buscar texto (mín 3 chars):")
    
    abas_est = listar_abas_estacoes(client, spread_id)
    abas_ops = ["Abordagem"] + abas_est
    
    abas_sel = st.multiselect("Abas:", abas_ops, default=abas_ops)
    
    if st.button("Consultar", use_container_width=True):
        termo_clean = termo.strip()
        if len(termo_clean) < 3: 
            st.warning("Digite pelo menos 3 caracteres para consultar.")
        else:
            with st.spinner("Buscando..."):
                res = _buscar_por_texto_livre(client, spread_id, termo_clean, abas_sel)
            
            if res.empty: 
                st.info("Nenhum resultado encontrado.")
            else:
                st.success(f"Resultados encontrados: {len(res)}")
                
                for i, (_, row) in enumerate(res.iterrows(), start=1):
                    cabecalho = []
                    
                    if row.get("Fonte") == "BUSCA_TT":
                        cabecalho.append("🏷️ T&T")
                        ent_v = _get_tt_val(row, "Entidade")
                        pais_v = _get_tt_val(row, "País")
                        eq_v = _get_tt_val(row, "Equipamento")
                        frq_v = _get_tt_val(row, "Freq")
                        etiq_v = _get_tt_val(row, "Etiqueta")
                        num_v = _get_tt_val(row, "Num_Etiqueta")
                        if ent_v: cabecalho.append(ent_v)
                        if pais_v: cabecalho.append(pais_v)
                        if eq_v: cabecalho.append(eq_v)
                        if frq_v: cabecalho.append(f"{frq_v} MHz")
                        if etiq_v: cabecalho.append(etiq_v)
                        if num_v: cabecalho.append(f"Nº {num_v}")
                        id_val = f"tt_{i}"
                    else:
                        aba_origem = row.get("Aba/Origem", "")
                        loc = row.get("Local", row.get("Local/Região", row.get("Estação", "")))
                        if not loc and aba_origem: loc = aba_origem
                        if loc: cabecalho.append(str(loc))
                        
                        dt = row.get("Data", row.get("Dia", ""))
                        if dt: cabecalho.append(str(dt))
                        
                        fr = row.get("Frequência (MHz)", row.get("Frequência", ""))
                        if fr: cabecalho.append(f"{fr} MHz")
                        
                        id_val = row.get("ID", "")
                        if id_val: cabecalho.append(f"ID {id_val}")
                    
                    titulo_expander = " | ".join(cabecalho) if cabecalho else f"Resultado #{i}"

                    with st.expander(titulo_expander):
                        key_prefix = f"busca_{i}_{id_val}"
                        render_ocorrencia_readonly(row, key_prefix=key_prefix)

    if botao_voltar(key="voltar_busca"): 
        st.session_state.view = 'main_menu'
        st.rerun()

def tela_tabela_ute(client, spread_id):
    render_header()
    
    evento_atual = st.session_state.get('evento_nome', 'Evento')
    st.markdown(f"#### Atos de UTE - {evento_atual}") 
    
    st.markdown(
        "<p style='text-align: center; font-size: small; margin-top: -0.5rem; margin-bottom: 0.5rem; color: #555;'>(gire o celular ⟳)</p>", 
        unsafe_allow_html=True
    )
    
    st.markdown("""
    <script>
    function copyToClipboard(text, element) {
        const el = document.createElement('textarea');
        el.value = text;
        el.style.position = 'absolute';
        el.style.left = '-9999px';
        document.body.appendChild(el);
        el.select();
        document.execCommand('copy');
        document.body.removeChild(el);
        element.innerHTML = 'Copiado!';
        setTimeout(() => { element.innerHTML = text; }, 1500);
    }
    </script>
    """, unsafe_allow_html=True)
    
    df = carregar_dados_ute(client, spread_id)
    
    if not df.empty:
        st.markdown("<p style='text-align: center; font-size: 0.9rem; color: #555; margin-bottom: 0;'><b>Ordenar tabela por:</b></p>", unsafe_allow_html=True)
        
        col1, col2 = st.columns([2, 1])
        with col1:
            coluna_ordem = st.selectbox(
                "Coluna", 
                ["Frequência (MHz)", "País/Entidade", "Local", "Processo SEI"], 
                label_visibility="collapsed"
            )
        with col2:
            direcao = st.selectbox(
                "Direção", 
                ["Crescente", "Decrescente"], 
                label_visibility="collapsed"
            )
            
        ascendente = True if direcao == "Crescente" else False
        
        if coluna_ordem == "Frequência (MHz)":
            df['_ordem_temp'] = pd.to_numeric(df['Frequência (MHz)'].astype(str).str.replace(',', '.'), errors='coerce').fillna(0)
            df = df.sort_values(by='_ordem_temp', ascending=ascendente)
            df = df.drop(columns=['_ordem_temp'])
        else:
            df = df.sort_values(by=coluna_ordem, ascending=ascendente)
            
        html = "<table class='ute-table'><thead><tr>"
        html += "<th>País/Entidade</th>"
        html += "<th>Local</th>"
        html += "<th>Frequência (MHz)</th>"
        html += "<th>Processo SEI</th>"
        html += "</tr></thead><tbody>"
        
        for _, row in df.iterrows():
            proc = str(row['Processo SEI'])
            html += f"<tr><td>{row['País/Entidade']}</td><td>{row['Local']}</td><td>{row['Frequência (MHz)']}</td>"
            html += f"<td class='copyable-cell' onclick='copyToClipboard(\"{proc}\", this)'>{proc}</td></tr>"
        html += "</tbody></table>"
        
        st.markdown(html, unsafe_allow_html=True)
    else:
        st.info("Sem dados de UTE.")
    
    c1, c2 = st.columns(2)
    c1.link_button("SEI Interno", "https://sei.anatel.gov.br", use_container_width=True)
    c2.link_button("SEI Público", "https://sei.anatel.gov.br/sei/modulos/pesquisa/md_pesq_processo_pesquisar.php?acao_externa=protocolo_pesquisar&acao_origem_externa=protocolo_pesquisar&id_orgao_acesso_externo=0", use_container_width=True)
    
    if botao_voltar(): st.session_state.view = 'main_menu'; st.rerun()

# =========================== MAIN ===========================
try:
    client_g = obter_cliente_gspread()
    
    if 'view' not in st.session_state: st.session_state.view = 'selecao'
    if 'spreadsheet_id' not in st.session_state: st.session_state.spreadsheet_id = None

    if st.session_state.view == 'selecao' or not st.session_state.spreadsheet_id:
        tela_selecao_evento(client_g)
    else:
        sp_id = st.session_state.spreadsheet_id
        if st.session_state.view == 'main_menu': tela_menu_principal(client_g, sp_id)
        elif st.session_state.view == 'consultar': tela_consultar(client_g, sp_id)
        elif st.session_state.view == 'inserir': tela_inserir(client_g, sp_id)
        elif st.session_state.view == 'bsr_erb': tela_bsr_erb(client_g, sp_id)
        elif st.session_state.view == 'busca': tela_busca(client_g, sp_id)
        elif st.session_state.view == 'tabela_ute': tela_tabela_ute(client_g, sp_id)
        elif st.session_state.view == 'tt': tela_tt(client_g, sp_id)

except Exception as e:
    st.error("Erro fatal na aplicação.")
    st.exception(e)
