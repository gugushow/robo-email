#!/usr/bin/env python3
"""
Robô de envio de e-mails para transportadoras — um e-mail por vez, com intervalo fixo.

Ordem de envio:
  1. Região (ordem definida em config.json; começa pelo Sudeste).
  2. Dentro da região, intercala CAPITAL e INTERIOR (capital, interior, capital, interior...),
     cada grupo ordenado da cidade mais populosa para a menos populosa.
  3. Só envia para um estado quando, NO FUSO DAQUELE ESTADO, estiver dentro do horário
     configurado (padrão 08:00 às 18:00, segunda a sexta).

Cada contato recebe o 1º e-mail e, se não responder em N dias úteis, UM follow-up.
Proteções da conta: checa se o domínio de cada e-mail existe antes de enviar, lê os avisos
de "não entregue" e pausa sozinho se a taxa de retorno passar do limite.
Todo dia útil, no fim da tarde, manda um resumo para o seu e-mail.
Os registros em dados/ guardam só códigos (HMAC) dos e-mails, nunca os endereços.
"""
import argparse
import csv
import email.header
import email.utils
import hashlib
import hmac
import imaplib
import io
import json
import os
import re
import smtplib
import ssl
import subprocess
import sys
import time
import unicodedata
import urllib.request
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.abspath(__file__))
DADOS = os.path.join(BASE, "dados")
ARQ_CONFIG = os.path.join(BASE, "config.json")
ARQ_MENSAGEM = os.path.join(BASE, "mensagem.txt")
ARQ_MENSAGEM_FOLLOWUP = os.path.join(BASE, "mensagem_followup.txt")
ARQ_LISTA_CIFRADA = os.path.join(DADOS, "contatos.csv.enc")
ARQ_LISTA_ABERTA = os.path.join(BASE, "contatos.csv")  # só para uso local, nunca suba ao GitHub
ARQ_ENVIADOS = os.path.join(DADOS, "enviados.txt")
ARQ_DESCADASTRO = os.path.join(DADOS, "descadastrados.txt")
ARQ_FALHAS = os.path.join(DADOS, "falhas.txt")
ARQ_ESTADO = os.path.join(DADOS, "estado.json")
ARQ_POPULACAO = os.path.join(DADOS, "populacao.json")
ARQ_FOLLOWUPS = os.path.join(DADOS, "followups.txt")
ARQ_RESPONDIDOS = os.path.join(DADOS, "respondidos.txt")
ARQ_DOMINIOS = os.path.join(DADOS, "dominios.json")
TZ_BR = ZoneInfo("America/Sao_Paulo")

# ---------------------------------------------------------------- geografia do Brasil
REGIAO_POR_UF = {
    "SP": "Sudeste", "RJ": "Sudeste", "MG": "Sudeste", "ES": "Sudeste",
    "PR": "Sul", "SC": "Sul", "RS": "Sul",
    "MT": "Centro-Oeste", "MS": "Centro-Oeste", "GO": "Centro-Oeste", "DF": "Centro-Oeste",
    "BA": "Nordeste", "SE": "Nordeste", "AL": "Nordeste", "PE": "Nordeste", "PB": "Nordeste",
    "RN": "Nordeste", "CE": "Nordeste", "PI": "Nordeste", "MA": "Nordeste",
    "PA": "Norte", "AP": "Norte", "AM": "Norte", "RR": "Norte", "RO": "Norte",
    "AC": "Norte", "TO": "Norte",
}
CAPITAL_POR_UF = {
    "SP": "São Paulo", "RJ": "Rio de Janeiro", "MG": "Belo Horizonte", "ES": "Vitória",
    "PR": "Curitiba", "SC": "Florianópolis", "RS": "Porto Alegre",
    "MT": "Cuiabá", "MS": "Campo Grande", "GO": "Goiânia", "DF": "Brasília",
    "BA": "Salvador", "SE": "Aracaju", "AL": "Maceió", "PE": "Recife", "PB": "João Pessoa",
    "RN": "Natal", "CE": "Fortaleza", "PI": "Teresina", "MA": "São Luís",
    "PA": "Belém", "AP": "Macapá", "AM": "Manaus", "RR": "Boa Vista", "RO": "Porto Velho",
    "AC": "Rio Branco", "TO": "Palmas",
}
# Fuso oficial de cada estado (o Brasil não tem horário de verão desde 2019).
FUSO_POR_UF = {
    "SP": "America/Sao_Paulo", "RJ": "America/Sao_Paulo", "MG": "America/Sao_Paulo",
    "ES": "America/Sao_Paulo", "PR": "America/Sao_Paulo", "SC": "America/Sao_Paulo",
    "RS": "America/Sao_Paulo", "GO": "America/Sao_Paulo", "DF": "America/Sao_Paulo",
    "MT": "America/Cuiaba", "MS": "America/Campo_Grande",                   # UTC-4
    "BA": "America/Bahia", "SE": "America/Maceio", "AL": "America/Maceio",
    "PE": "America/Recife", "PB": "America/Fortaleza", "RN": "America/Fortaleza",
    "CE": "America/Fortaleza", "PI": "America/Fortaleza", "MA": "America/Fortaleza",
    "PA": "America/Belem", "AP": "America/Belem", "TO": "America/Araguaina",
    "AM": "America/Manaus", "RR": "America/Boa_Vista", "RO": "America/Porto_Velho",  # UTC-4
    "AC": "America/Rio_Branco",                                                     # UTC-5
}
NOMES_UF = {  # aceita o nome do estado por extenso na planilha
    "sao paulo": "SP", "rio de janeiro": "RJ", "minas gerais": "MG", "espirito santo": "ES",
    "parana": "PR", "santa catarina": "SC", "rio grande do sul": "RS", "mato grosso": "MT",
    "mato grosso do sul": "MS", "goias": "GO", "distrito federal": "DF", "bahia": "BA",
    "sergipe": "SE", "alagoas": "AL", "pernambuco": "PE", "paraiba": "PB",
    "rio grande do norte": "RN", "ceara": "CE", "piaui": "PI", "maranhao": "MA", "para": "PA",
    "amapa": "AP", "amazonas": "AM", "roraima": "RR", "rondonia": "RO", "acre": "AC",
    "tocantins": "TO",
}


# ---------------------------------------------------------------- utilidades
def log(msg):
    print(f"[{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')} UTC] {msg}", flush=True)


def normalizar(txt):
    txt = unicodedata.normalize("NFKD", str(txt or "")).encode("ascii", "ignore").decode()
    txt = re.sub(r"[^a-z0-9 ]", " ", txt.lower())
    return re.sub(r"\s+", " ", txt).strip()


def hash_email(e):
    """Identificador do e-mail que NÃO pode ser revertido nem testado sem a chave secreta.
    Usa HMAC-SHA256 com a CHAVE_LISTA: mesmo quem tiver um e-mail em mãos não consegue
    descobrir se ele está em enviados.txt / descadastrados.txt sem conhecer a chave."""
    chave = (os.environ.get("CHAVE_LISTA") or os.environ.get("ROBO_SAL") or "").strip()
    dado = e.strip().lower().encode()
    if chave:
        return hmac.new(chave.encode(), dado, hashlib.sha256).hexdigest()[:32]
    return hashlib.sha256(dado).hexdigest()[:24]  # uso local sem chave


def mascarar(e):
    """Nunca mostra o e-mail completo no log (os logs do GitHub podem ser públicos)."""
    try:
        u, d = e.split("@", 1)
        return f"{u[0]}***@{d[0]}***.{d.rsplit('.', 1)[-1]}"
    except Exception:
        return "***"


def ler_hashes(caminho):
    if not os.path.exists(caminho):
        return {}
    out = {}
    with open(caminho, encoding="utf-8") as f:
        for linha in f:
            partes = linha.strip().split(";")
            if partes and partes[0]:
                out[partes[0]] = partes[1] if len(partes) > 1 else ""
    return out


def anexar(caminho, linha):
    with open(caminho, "a", encoding="utf-8") as f:
        f.write(linha + "\n")


def carregar_json(caminho, padrao):
    if os.path.exists(caminho):
        with open(caminho, encoding="utf-8") as f:
            return json.load(f)
    return padrao


def salvar_json(caminho, dados):
    with open(caminho, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=1, sort_keys=True)


# ---------------------------------------------------------------- lista de contatos
def ler_bytes_da_lista():
    chave = os.environ.get("CHAVE_LISTA", "").strip()
    if os.path.exists(ARQ_LISTA_CIFRADA) and chave:
        from cryptography.fernet import Fernet
        with open(ARQ_LISTA_CIFRADA, "rb") as f:
            return Fernet(chave.encode()).decrypt(f.read())
    if os.path.exists(ARQ_LISTA_ABERTA):
        with open(ARQ_LISTA_ABERTA, "rb") as f:
            return f.read()
    sys.exit("ERRO: lista não encontrada. Use dados/contatos.csv.enc + segredo CHAVE_LISTA "
             "(GitHub) ou um contatos.csv na pasta do robô (uso local).")


def decodificar(b):
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "ignore")


COLUNAS = {  # nomes aceitos para cada coluna (sem acento, minúsculo)
    "email": ["email", "e mail", "e_mail", "mail", "endereco de email"],
    "empresa": ["empresa", "razao social", "nome fantasia", "transportadora", "nome"],
    "cidade": ["cidade", "municipio"],
    "uf": ["uf", "estado", "sigla uf"],
    "populacao": ["populacao", "habitantes"],
    "contato": ["contato", "nome contato", "responsavel"],
}


def carregar_contatos():
    texto = decodificar(ler_bytes_da_lista())
    amostra = texto[:5000]
    sep = ";" if amostra.count(";") > amostra.count(",") else ","
    leitor = csv.DictReader(io.StringIO(texto), delimiter=sep)
    mapa = {}
    for col in leitor.fieldnames or []:
        n = normalizar(col).replace("_", " ")
        for chave, nomes in COLUNAS.items():
            if chave not in mapa and n in nomes:
                mapa[chave] = col
    falta = [c for c in ("email", "cidade", "uf") if c not in mapa]
    if falta:
        sys.exit(f"ERRO: a planilha precisa das colunas {falta}. Colunas encontradas: {leitor.fieldnames}")

    contatos, vistos, ignorados = [], set(), 0
    for linha in leitor:
        g = lambda k: (linha.get(mapa[k]) or "").strip() if k in mapa else ""
        # uma célula pode ter vários e-mails separados por ; , ou espaço — usa cada um
        emails = re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", g("email"))
        uf = g("uf").upper()
        if len(uf) != 2:
            uf = NOMES_UF.get(normalizar(uf), uf)
        if uf not in REGIAO_POR_UF or not emails:
            ignorados += 1
            continue
        for e in emails:
            h = hash_email(e)
            if h in vistos:
                continue
            vistos.add(h)
            pop = re.sub(r"\D", "", g("populacao"))
            contatos.append({
                "email": e.lower(), "hash": h, "empresa": g("empresa"), "contato": g("contato"),
                "cidade": g("cidade"), "uf": uf, "regiao": REGIAO_POR_UF[uf],
                "capital": normalizar(g("cidade")) == normalizar(CAPITAL_POR_UF[uf]),
                "populacao": int(pop) if pop else None,
            })
    log(f"Lista carregada: {len(contatos)} e-mails únicos ({ignorados} linhas ignoradas por UF/e-mail inválido).")
    return contatos


# ---------------------------------------------------------------- população (IBGE)
URL_IBGE = ("https://servicodados.ibge.gov.br/api/v3/agregados/6579/periodos/-1/"
            "variaveis/9324?localidades=N6[all]")


def preencher_populacao(contatos):
    cache = carregar_json(ARQ_POPULACAO, {})
    faltando = [c for c in contatos if c["populacao"] is None]
    if faltando and not cache:
        try:
            log("Baixando população dos municípios (IBGE)...")
            with urllib.request.urlopen(URL_IBGE, timeout=90) as r:
                dados = json.loads(r.read().decode("utf-8"))
            for serie in dados[0]["resultados"][0]["series"]:
                nome = serie["localidade"]["nome"]          # ex.: "Campinas - SP"
                cidade, _, uf = nome.rpartition(" - ")
                valor = list(serie["serie"].values())[-1]
                if str(valor).isdigit():
                    cache[f"{normalizar(cidade)}|{uf.strip()}"] = int(valor)
            salvar_json(ARQ_POPULACAO, cache)
            log(f"População de {len(cache)} municípios salva em dados/populacao.json.")
        except Exception as ex:
            log(f"AVISO: não foi possível consultar o IBGE ({ex}). Cidades sem população vão para o fim da fila.")
    sem_match = set()
    for c in faltando:
        p = cache.get(f"{normalizar(c['cidade'])}|{c['uf']}")
        if p is None:
            sem_match.add(f"{c['cidade']}/{c['uf']}")
        c["populacao"] = p or 0
    if sem_match and cache:
        log(f"AVISO: {len(sem_match)} cidades sem população encontrada (confira a grafia): "
            + ", ".join(sorted(sem_match)[:15]) + (" ..." if len(sem_match) > 15 else ""))


# ---------------------------------------------------------------- regras de horário
def estado_aberto(uf, agora_utc, cfg):
    if os.environ.get("ROBO_IGNORAR_HORARIO") == "1":  # botão "Teste agora" do workflow
        return True
    local = agora_utc.astimezone(ZoneInfo(FUSO_POR_UF[uf]))
    if local.weekday() not in cfg["dias_da_semana"]:
        return False
    if local.strftime("%Y-%m-%d") in cfg.get("feriados", []):
        return False
    hhmm = local.strftime("%H:%M")
    return cfg["hora_inicio"] <= hhmm < cfg["hora_fim"]


def chave_ordem(c):
    return (-c["populacao"], normalizar(c["cidade"]), normalizar(c["empresa"]), c["hash"])


def escolher_proximo(pendentes, agora_utc, cfg, estado):
    """Devolve o próximo contato a receber, ou None se nenhum estado estiver no horário."""
    abertos = [c for c in pendentes if estado_aberto(c["uf"], agora_utc, cfg)]
    if not abertos:
        return None
    ordem = cfg["ordem_regioes"]
    por_regiao = {r: [c for c in abertos if c["regiao"] == r] for r in ordem}

    if cfg.get("modo_regioes", "sequencial") == "rodizio":
        inicio = (ordem.index(estado.get("ultima_regiao")) + 1) if estado.get("ultima_regiao") in ordem else 0
        sequencia = ordem[inicio:] + ordem[:inicio]
    else:  # sequencial: termina uma região antes de passar à próxima (usa a próxima só se a atual estiver fora do horário)
        sequencia = ordem

    for regiao in sequencia:
        grupo = por_regiao.get(regiao) or []
        if not grupo:
            continue
        capitais = sorted([c for c in grupo if c["capital"]], key=chave_ordem)
        interior = sorted([c for c in grupo if not c["capital"]], key=chave_ordem)
        vez = estado.setdefault("alternancia", {}).get(regiao, 0)
        n_cap = cfg.get("intercalar", {}).get("capitais", 1)
        n_int = cfg.get("intercalar", {}).get("interior", 1)
        quer_capital = (vez % (n_cap + n_int)) < n_cap
        primeiro, segundo = (capitais, interior) if quer_capital else (interior, capitais)
        escolhido = (primeiro or segundo)[0]
        estado["alternancia"][regiao] = vez + 1
        estado["ultima_regiao"] = regiao
        return escolhido
    return None


def proxima_abertura(pendentes, agora_utc, cfg, limite_min):
    """Minutos até algum estado pendente abrir (dentro do limite), ou None."""
    ufs = {c["uf"] for c in pendentes}
    for m in range(1, int(limite_min) + 1):
        t = agora_utc + timedelta(minutes=m)
        if any(estado_aberto(uf, t, cfg) for uf in ufs):
            return m
    return None


def limite_do_dia(cfg, contatos, enviados, agora_utc):
    """Aquecimento da conta: 1ª semana 50/dia, 2ª 100, 3ª 200, depois 330 (config.json).
    A contagem começa no 1º e-mail enviado para a lista ATUAL (testes com outra lista não contam)."""
    limite = int(cfg["limite_diario"])
    etapas = cfg.get("aquecimento_por_semana") or []
    if not etapas:
        return limite
    da_lista = {c["hash"] for c in contatos}
    datas = [ts for h, ts in enviados.items() if h in da_lista and ts]
    if not datas:
        return min(limite, int(etapas[0]))
    semanas = (agora_utc - datetime.fromisoformat(min(datas))).days // 7
    return min(limite, int(etapas[min(semanas, len(etapas) - 1)]))


# ---------------------------------------------------------------- registros (dados/*.txt)
class Registros:
    """Tudo que o robô precisa lembrar entre execuções. Cada linha: código;data_utc;extra."""

    def __init__(self):
        self.enviados, self.msgid_para_hash = {}, {}
        for h, campos in self._ler(ARQ_ENVIADOS):
            self.enviados[h] = campos[0] if campos else ""
            if len(campos) > 1 and campos[1]:
                self.msgid_para_hash[campos[1]] = h
        self.msgid_original = {h: m for m, h in self.msgid_para_hash.items()}
        self.followups = {}
        for h, campos in self._ler(ARQ_FOLLOWUPS):
            self.followups[h] = campos[0] if campos else ""
            if len(campos) > 1 and campos[1]:
                self.msgid_para_hash[campos[1]] = h
        self.respondidos = {h: (c[0] if c else "") for h, c in self._ler(ARQ_RESPONDIDOS)}
        self.descadastrados = {h: (c[0] if c else "") for h, c in self._ler(ARQ_DESCADASTRO)}
        self.falhas = {h: (c[0] if c else "", c[1] if len(c) > 1 else "") for h, c in self._ler(ARQ_FALHAS)}

    @staticmethod
    def _ler(caminho):
        if not os.path.exists(caminho):
            return []
        with open(caminho, encoding="utf-8") as f:
            return [(p[0], p[1:]) for p in (l.strip().split(";") for l in f) if p and p[0]]

    @staticmethod
    def agora():
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def add_enviado(self, h, msgid):
        ts = self.agora()
        self.enviados[h] = ts
        self.msgid_para_hash[msgid] = h
        self.msgid_original[h] = msgid
        anexar(ARQ_ENVIADOS, f"{h};{ts};{msgid}")

    def add_followup(self, h, msgid):
        ts = self.agora()
        self.followups[h] = ts
        self.msgid_para_hash[msgid] = h
        anexar(ARQ_FOLLOWUPS, f"{h};{ts};{msgid}")

    def add_respondido(self, h):
        if h not in self.respondidos:
            self.respondidos[h] = self.agora()
            anexar(ARQ_RESPONDIDOS, f"{h};{self.respondidos[h]}")
            return True
        return False

    def add_descadastro(self, h):
        if h not in self.descadastrados:
            self.descadastrados[h] = self.agora()
            anexar(ARQ_DESCADASTRO, f"{h};{self.descadastrados[h]}")
            return True
        return False

    def add_falha(self, h, motivo):
        if h not in self.falhas:
            ts = self.agora()
            self.falhas[h] = (ts, motivo)
            anexar(ARQ_FALHAS, f"{h};{ts};{motivo}")
            return True
        return False

    def bloqueado(self, h):
        return h in self.descadastrados or h in self.falhas


def data_br(ts_iso):
    return datetime.fromisoformat(ts_iso).astimezone(TZ_BR).date()


# ---------------------------------------------------------------- proteção 1: domínio existe?
def verificar_dominios(contatos, reg):
    """Antes de enviar, confere se o domínio de cada e-mail recebe e-mails (registro MX).
    Domínio inexistente = e-mail que voltaria = ponto negativo para a conta. Marca como falha sem enviar."""
    try:
        import dns.exception
        import dns.resolver
    except ImportError:
        log("AVISO: dnspython não instalado; verificação de domínios pulada.")
        return
    cache = carregar_json(ARQ_DOMINIOS, {})
    pend = [c for c in contatos if c["hash"] not in reg.enviados and not reg.bloqueado(c["hash"])]
    dominios = {c["email"].split("@")[1] for c in pend}
    resolvedor = dns.resolver.Resolver()
    resolvedor.lifetime = 6
    # teste de sanidade: se nem gmail.com/outlook.com resolvem, o DNS do servidor está com problema
    # e NÃO podemos marcar ninguém como inválido.
    try:
        for conhecido in ("gmail.com", "outlook.com"):
            resolvedor.resolve(conhecido, "MX")
    except Exception:
        log("AVISO: DNS do servidor não está respondendo direito; verificação de domínios pulada desta vez.")
        return
    checados = 0
    for d in sorted(dominios):
        k = hash_email(d)
        if k in cache:
            continue
        status = None
        try:
            resolvedor.resolve(d, "MX")
            status = "ok"
        except dns.resolver.NXDOMAIN:
            status = "invalido"
        except dns.resolver.NoAnswer:
            try:
                resolvedor.resolve(d, "A")
                status = "ok"
            except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
                status = "invalido"
            except dns.exception.DNSException:
                status = None
        except dns.exception.DNSException:
            status = None  # erro temporário: tenta de novo na próxima execução
        if status:
            cache[k] = status
            checados += 1
    salvar_json(ARQ_DOMINIOS, cache)
    marcados = sum(1 for c in pend if cache.get(hash_email(c["email"].split("@")[1])) == "invalido"
                   and reg.add_falha(c["hash"], "dominio"))
    if checados or marcados:
        log(f"Domínios verificados: {checados} novos. {marcados} contato(s) com domínio inexistente retirados da fila.")


# ---------------------------------------------------------------- proteção 2: retornos / respostas / SAIR
RE_RETORNO = re.compile(r"delivery status notification|undeliver|nao entregue|não entregue|failure notice|"
                        r"returned mail|delivery failure|mail delivery|nao foi possivel entregar|"
                        r"não foi possível entregar|address not found|endereco nao encontrado", re.I)
RE_AUTO = re.compile(r"resposta autom|automatic reply|auto.?reply|autoreply|out of office|fora do escritorio|"
                     r"fora do escritório|ausente|ausencia|ausência|ferias|férias|recebemos sua mensagem|"
                     r"recebemos seu e-?mail|mensagem recebida", re.I)
RE_SAIR = re.compile(r"(^|\W)sair(\W|$)|descadastr|unsubscribe|remover|remova|retirar da lista|"
                     r"nao enviar|não enviar|nao quero receber|não quero receber", re.I)
RE_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def _decodificar_cabecalho(v):
    try:
        return str(email.header.make_header(email.header.decode_header(v or "")))
    except Exception:
        return v or ""


def processar_caixa(usuario, senha, cfg, estado, reg, por_hash):
    """Lê só as mensagens NOVAS da caixa de entrada (desde a última leitura) e classifica:
    aviso de não-entrega -> falha 'retorno'; pedido de SAIR -> descadastro;
    resposta automática -> ignora; resposta de verdade -> 'respondido' (não recebe follow-up)."""
    cont = {"retornos": 0, "descadastros": 0, "respostas": 0}
    try:
        with imaplib.IMAP4_SSL(cfg["imap_servidor"], timeout=60) as m:
            m.login(usuario, senha)
            typ, _ = m.select("INBOX", readonly=True)
            validade = (m.untagged_responses.get("UIDVALIDITY") or [b"0"])[0]
            validade = validade.decode() if isinstance(validade, bytes) else str(validade)
            if estado.get("imap_uidvalidity") != validade:
                estado["imap_uidvalidity"], estado["imap_ultimo_uid"] = validade, 0
            if not estado.get("imap_desde"):  # nunca varre o histórico antigo da caixa
                estado["imap_desde"] = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%d-%b-%Y")
            typ, data = m.uid("search", None, f'(SINCE {estado["imap_desde"]})')
            uids = [int(u) for u in (data[0].split() if typ == "OK" and data and data[0] else [])]
            novos = [u for u in uids if u > int(estado.get("imap_ultimo_uid", 0))]
            campos = "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT IN-REPLY-TO REFERENCES AUTO-SUBMITTED " \
                     "X-AUTOREPLY X-AUTORESPOND X-FAILED-RECIPIENTS PRECEDENCE)])"
            for i in range(0, len(novos), 200):
                lote = novos[i:i + 200]
                typ, data = m.uid("fetch", ",".join(map(str, lote)), campos)
                for item in data or []:
                    if not isinstance(item, tuple):
                        continue
                    mu = re.search(rb"UID (\d+)", item[0])
                    if not mu:
                        continue
                    uid = int(mu.group(1))
                    cab = email.message_from_bytes(item[1])
                    _classificar(m, uid, cab, usuario, reg, por_hash, cont)
                    estado["imap_ultimo_uid"] = max(int(estado.get("imap_ultimo_uid", 0)), uid)
    except Exception as ex:
        log(f"AVISO: não foi possível ler a caixa de entrada ({type(ex).__name__}: {ex}).")
    if any(cont.values()):
        log(f"Caixa de entrada: {cont['respostas']} resposta(s), {cont['descadastros']} descadastro(s), "
            f"{cont['retornos']} retorno(s) de não-entrega.")
    return cont


def _corpo(m, uid, limite=20000):
    typ, data = m.uid("fetch", str(uid), f"(BODY.PEEK[TEXT]<0.{limite}>)")
    for item in data or []:
        if isinstance(item, tuple):
            return item[1].decode("utf-8", "ignore")
    return ""


def _classificar(m, uid, cab, usuario, reg, por_hash, cont):
    de = email.utils.parseaddr(_decodificar_cabecalho(cab.get("From")))[1].lower()
    assunto = _decodificar_cabecalho(cab.get("Subject"))
    if not de or de == usuario.lower():
        return
    # 1) aviso de não-entrega (bounce)
    if de.split("@")[0] in ("mailer-daemon", "postmaster") or RE_RETORNO.search(assunto):
        alvos = set(RE_EMAIL.findall(cab.get("X-Failed-Recipients", "")))
        if not alvos:
            alvos = set(RE_EMAIL.findall(_corpo(m, uid)))
        for e in alvos:
            h = hash_email(e)
            if h in por_hash and (h in reg.enviados) and reg.add_falha(h, "retorno"):
                cont["retornos"] += 1
        return
    # 2) de quem é? pelo remetente ou pela conversa (In-Reply-To / References)
    h = hash_email(de) if hash_email(de) in por_hash else None
    if h is None:
        refs = (cab.get("In-Reply-To", "") + " " + cab.get("References", "")).split()
        h = next((reg.msgid_para_hash[r] for r in refs if r in reg.msgid_para_hash), None)
    if h is None:
        return
    # 3) pedido para sair
    if RE_SAIR.search(assunto) or RE_SAIR.search(_corpo(m, uid, 600).split("\n>")[0][:400]):
        if reg.add_descadastro(h):
            cont["descadastros"] += 1
        return
    # 4) resposta automática (férias, "recebemos sua mensagem"...) não conta como resposta
    auto = (cab.get("Auto-Submitted", "no").lower() not in ("", "no") or cab.get("X-Autoreply")
            or cab.get("X-Autorespond") or cab.get("Precedence", "").lower() in ("auto_reply", "bulk", "junk")
            or RE_AUTO.search(assunto))
    if auto:
        return
    if reg.add_respondido(h):
        cont["respostas"] += 1


def taxa_retorno(estado, reg):
    desde = estado.get("retomado_em", "")
    env = [h for h, ts in reg.enviados.items() if ts >= desde]
    ret = [h for h in env if reg.falhas.get(h, ("", ""))[1] == "retorno"]
    return len(env), len(ret)


# ---------------------------------------------------------------- follow-up
def dias_uteis_desde(ts_iso, agora_utc, cfg):
    d, hoje = data_br(ts_iso), agora_utc.astimezone(TZ_BR).date()
    n = 0
    while d < hoje:
        d += timedelta(days=1)
        if d.weekday() in cfg["dias_da_semana"] and d.isoformat() not in cfg.get("feriados", []):
            n += 1
    return n


def followups_devidos(contatos, reg, agora_utc, cfg):
    fu = cfg.get("followup", {})
    if not fu.get("ativo"):
        return []
    dias = int(fu.get("dias_uteis", 5))
    devidos = [c for c in contatos
               if c["hash"] in reg.enviados and c["hash"] not in reg.followups
               and c["hash"] not in reg.respondidos and not reg.bloqueado(c["hash"])
               and dias_uteis_desde(reg.enviados[c["hash"]], agora_utc, cfg) >= dias]
    return sorted(devidos, key=lambda c: reg.enviados[c["hash"]])


# ---------------------------------------------------------------- e-mail
class Padrao(dict):
    def __missing__(self, k):
        return ""


RODAPE = ("\n\n--\nSe não quiser receber novos contatos, responda este e-mail com a palavra SAIR "
          "no assunto e seu endereço será removido da lista.")


def campos_do_contato(c, cfg=None):
    return Padrao(link_video=(cfg or {}).get("link_video", ""), empresa=c["empresa"] or "sua empresa", cidade=c["cidade"], uf=c["uf"],
                  contato=c["contato"] or "", saudacao=f"Olá, {c['contato']}" if c["contato"] else "Olá",
                  saudacao_equipe=(f"Olá, {c['contato']}" if c["contato"]
                                   else f"Olá, equipe de gestão da {c['empresa']}" if c["empresa"]
                                   else "Olá, equipe de gestão"))


def montar_mensagem(c, cfg, usuario, followup=False, msgid_original=None):
    arq = ARQ_MENSAGEM_FOLLOWUP if followup else ARQ_MENSAGEM
    with open(arq, encoding="utf-8") as f:
        corpo = f.read()
    campos = campos_do_contato(c, cfg)
    assunto = cfg["assunto"].format_map(campos)
    msg = EmailMessage()
    msg["From"] = email.utils.formataddr((cfg["remetente_nome"], usuario))
    msg["To"] = c["email"]
    msg["Subject"] = f"Re: {assunto}" if followup else assunto
    msg["Date"] = email.utils.formatdate(localtime=False)
    msg["Message-ID"] = email.utils.make_msgid(domain=usuario.split("@")[-1])
    if followup and msgid_original:  # mesma conversa do 1º e-mail
        msg["In-Reply-To"] = msgid_original
        msg["References"] = msgid_original
    if cfg.get("responder_para"):
        msg["Reply-To"] = cfg["responder_para"]
    msg["List-Unsubscribe"] = f"<mailto:{usuario}?subject=SAIR>"
    msg.set_content(corpo.format_map(campos).strip() + RODAPE)
    return msg


class FalhaLogin(Exception):
    pass


def enviar(msg, usuario, senha, cfg):
    contexto = ssl.create_default_context()
    with smtplib.SMTP_SSL(cfg["smtp_servidor"], cfg["smtp_porta"], context=contexto, timeout=60) as s:
        try:
            s.login(usuario, senha)
        except smtplib.SMTPAuthenticationError:
            raise
        except smtplib.SMTPServerDisconnected as ex:
            raise FalhaLogin(f"o servidor encerrou a conexão no login ({ex})")
        s.send_message(msg)


def limpar_usuario(bruto):
    """Aceita erros comuns de colagem: aspas, <...>, 'mailto:', espaços e caracteres invisíveis."""
    limpo = re.sub(r"[\u200b-\u200f\u2060\ufeff\s]", "", bruto or "")
    achado = RE_EMAIL.search(limpo)
    return achado.group(0) if achado else limpo


def diagnostico_usuario(valor):
    """Descreve o problema sem nunca mostrar o valor do segredo."""
    dicas = []
    if "@" not in valor:
        dicas.append("não tem '@' (coloque o endereço COMPLETO, ex.: fulano@gmail.com, não só o nome de usuário)")
    elif valor.count("@") > 1:
        dicas.append("tem mais de um '@'")
    else:
        dominio = valor.split("@", 1)[1]
        if "." not in dominio:
            dicas.append("falta o final do domínio depois do '@' (ex.: @gmail.com)")
        if dominio.lower().startswith("gmail") and dominio.lower() != "gmail.com":
            dicas.append("o domínio deveria ser exatamente gmail.com")
    if any(ord(ch) > 127 for ch in valor):
        dicas.append("tem acento ou caractere especial")
    if re.search(r"[,;:()\[\]\\\"' ]", valor):
        dicas.append("tem vírgula, espaço, aspas ou outro símbolo")
    return "; ".join(dicas) or "formato inesperado"


def validar_credenciais(usuario, senha, cfg=None):
    """Pega os erros mais comuns de cadastro dos segredos antes de tentar enviar."""
    problemas = []
    if not RE_EMAIL.fullmatch(usuario):
        problemas.append(f"EMAIL_USUARIO não parece um endereço de e-mail ({len(usuario)} caractere(s)): "
                         f"{diagnostico_usuario(usuario)}")
    eh_google = "gmail" in (cfg or {}).get("smtp_servidor", "smtp.gmail.com")
    if eh_google and not re.fullmatch(r"[a-zA-Z]{16}", senha):
        problemas.append(f"EMAIL_SENHA_APP deveria ter 16 letras (senha de app do Google); tem {len(senha)} caractere(s)")
    elif not eh_google and len(senha) < 4:
        problemas.append(f"EMAIL_SENHA_APP parece vazia ou incompleta ({len(senha)} caractere(s))")
    if problemas:
        sys.exit("ERRO nos segredos do GitHub: " + "; ".join(problemas)
                 + ". Corrija em Settings → Secrets and variables → Actions (lápis ao lado do nome).")


# ---------------------------------------------------------------- resumo diário
def talvez_enviar_resumo(cfg, estado, reg, contatos, usuario, senha, forcar=False):
    agora = datetime.now(timezone.utc)
    local = agora.astimezone(TZ_BR)
    hoje = local.date()
    if not forcar:
        if not cfg.get("resumo", {}).get("ativo", True):
            return
        if local.strftime("%H:%M") < cfg.get("resumo", {}).get("hora", "17:00"):
            return
        if estado.get("ultimo_resumo") == hoje.isoformat() or local.weekday() not in cfg["dias_da_semana"]:
            return
    por_hash = {c["hash"]: c for c in contatos}
    de_hoje = lambda d: {h for h, ts in d.items() if ts and data_br(ts) == hoje and h in por_hash}
    env, fu, resp, desc = de_hoje(reg.enviados), de_hoje(reg.followups), de_hoje(reg.respondidos), de_hoje(reg.descadastrados)
    falhas_hoje = {h for h, (ts, mot) in reg.falhas.items() if ts and data_br(ts) == hoje and h in por_hash}
    da_lista = lambda d: [h for h in d if h in por_hash]
    tot_env = len(da_lista(reg.enviados))
    tot_resp = len(da_lista(reg.respondidos))
    pend = sum(1 for c in contatos if c["hash"] not in reg.enviados and not reg.bloqueado(c["hash"]))
    n_env, n_ret = taxa_retorno(estado, reg)

    def linha(h):
        c = por_hash[h]
        return f"  • {c['empresa'] or '(sem nome)'} — {c['cidade']}/{c['uf']} — {c['email']}"

    partes = [f"Resumo do robô de e-mails — {hoje:%d/%m/%Y}", ""]
    if estado.get("pausado"):
        partes += [f"⚠️ ROBÔ PAUSADO: {estado['pausado']}",
                   "Para retomar: Actions → Robô de e-mails → Run workflow → marque 'Retomar após pausa'.", ""]
    partes += [f"Hoje: {len(env)} primeiro(s) e-mail(s), {len(fu)} follow-up(s), {len(resp)} resposta(s), "
               f"{len(desc)} descadastro(s), {len(falhas_hoje)} endereço(s) inválido(s)/retornado(s).", ""]
    if resp:
        partes += ["RESPONDERAM HOJE (responda/ligue o quanto antes):"] + [linha(h) for h in sorted(resp)] + [""]
    if desc:
        partes += ["Pediram para sair (já bloqueados):"] + [linha(h) for h in sorted(desc)] + [""]
    partes += [
        "Totais da campanha:",
        f"  Contatos na lista: {len(contatos)}",
        f"  Já receberam o 1º e-mail: {tot_env}   |   Follow-ups enviados: {len(da_lista(reg.followups))}",
        f"  Respostas: {tot_resp}" + (f" ({tot_resp / tot_env:.1%} de quem recebeu)" if tot_env else ""),
        f"  Descadastros: {len(da_lista(reg.descadastrados))}   |   Inválidos/retornos: {len(da_lista(reg.falhas))}",
        f"  Taxa de retorno: {(n_ret / n_env if n_env else 0):.1%} (pausa automática acima de "
        f"{cfg.get('pausa_taxa_retorno', 0.05):.0%})",
        f"  Ainda na fila: {pend}   |   Limite de hoje: {limite_do_dia(cfg, contatos, reg.enviados, agora)} por dia",
    ]
    msg = EmailMessage()
    msg["From"] = email.utils.formataddr(("Robô de e-mails", usuario))
    msg["To"] = cfg.get("resumo", {}).get("para") or usuario
    msg["Subject"] = (f"Resumo {hoje:%d/%m}: {len(env) + len(fu)} enviados, {len(resp)} resposta(s)"
                      + (" — PAUSADO" if estado.get("pausado") else ""))
    msg.set_content("\n".join(partes))
    try:
        enviar(msg, usuario, senha, cfg)
        estado["ultimo_resumo"] = hoje.isoformat()
        log("Resumo do dia enviado para o seu e-mail.")
    except Exception as ex:
        log(f"AVISO: não foi possível enviar o resumo ({type(ex).__name__}).")


# ---------------------------------------------------------------- git (salvar progresso no GitHub)
def salvar_progresso_git(motivo):
    if os.environ.get("ROBO_GIT_COMMIT") != "1":
        return
    cmds = [
        ["git", "add", "dados"],
        ["git", "commit", "-q", "-m", f"Progresso do robô: {motivo} [skip ci]"],
        ["git", "pull", "-q", "--rebase", "--autostash"],
        ["git", "push", "-q"],
    ]
    for cmd in cmds:
        r = subprocess.run(cmd, cwd=BASE, capture_output=True, text=True)
        if r.returncode != 0 and cmd[1] == "commit":
            return  # nada a salvar
        if r.returncode != 0:
            log(f"AVISO: '{' '.join(cmd[:2])}' falhou: {r.stderr.strip()[:200]}")
            return


# ---------------------------------------------------------------- principal
def main():
    ap = argparse.ArgumentParser(description="Robô de e-mails para transportadoras")
    ap.add_argument("--simular", action="store_true", help="não envia; mostra a ordem de envio")
    ap.add_argument("--quantos", type=int, default=40, help="(com --simular) quantos mostrar")
    ap.add_argument("--inicio", help="(com --simular) data/hora inicial em UTC, ex.: 2026-12-21T10:00")
    ap.add_argument("--resumo-agora", action="store_true", help="só manda o resumo do dia e sai")
    args = ap.parse_args()

    cfg = carregar_json(ARQ_CONFIG, None)
    os.makedirs(DADOS, exist_ok=True)
    contatos = carregar_contatos()
    preencher_populacao(contatos)
    por_hash = {c["hash"]: c for c in contatos}
    reg = Registros()
    estado = carregar_json(ARQ_ESTADO, {})
    intervalo = int(cfg["intervalo_segundos"])

    def pendentes():
        return [c for c in contatos if c["hash"] not in reg.enviados and not reg.bloqueado(c["hash"])]

    # ---------- modo simulação: mostra a fila sem enviar nada
    if args.simular:
        t = (datetime.fromisoformat(args.inicio).replace(tzinfo=timezone.utc)
             if args.inicio else datetime.now(timezone.utc))
        fila, est, ja = pendentes(), json.loads(json.dumps(estado)), set()
        print(f"\nSimulação a partir de {t:%Y-%m-%d %H:%M} UTC — {len(fila)} pendentes "
              f"(limite de hoje: {limite_do_dia(cfg, contatos, reg.enviados, t)})\n")
        print(f"{'#':>4}  {'UTC':5}  {'local':5}  {'região':12} {'tipo':8} {'cidade/UF':28} {'pop':>11}  e-mail")
        n = 0
        while n < args.quantos:
            restantes = [c for c in fila if c["hash"] not in ja]
            if not restantes:
                break
            c = escolher_proximo(restantes, t, cfg, est)
            if c is None:
                m = proxima_abertura(restantes, t, cfg, 7 * 24 * 60)
                if m is None:
                    break
                t += timedelta(minutes=m)
                continue
            ja.add(c["hash"])
            n += 1
            local = t.astimezone(ZoneInfo(FUSO_POR_UF[c["uf"]]))
            print(f"{n:>4}  {t:%H:%M}  {local:%H:%M}  {c['regiao']:12} "
                  f"{'CAPITAL' if c['capital'] else 'interior':8} {(c['cidade'] + '/' + c['uf'])[:28]:28} "
                  f"{c['populacao']:>11,}  {mascarar(c['email'])}")
            t += timedelta(seconds=intervalo)
        return

    # ---------- envio real
    usuario = limpar_usuario(os.environ.get("EMAIL_USUARIO", ""))
    senha = os.environ.get("EMAIL_SENHA_APP", "").strip()
    if "gmail" in cfg.get("smtp_servidor", ""):
        senha = senha.replace(" ", "")  # a senha de app do Google vem em blocos com espaço
    if not usuario or not senha:
        sys.exit("ERRO: defina EMAIL_USUARIO e EMAIL_SENHA_APP (segredos do GitHub ou variáveis de ambiente).")

    validar_credenciais(usuario, senha, cfg)

    if args.resumo_agora:
        processar_caixa(usuario, senha, cfg, estado, reg, por_hash)
        talvez_enviar_resumo(cfg, estado, reg, contatos, usuario, senha, forcar=True)
        salvar_json(ARQ_ESTADO, estado)
        salvar_progresso_git("resumo")
        return

    # trava de segurança: não envia enquanto o texto tiver marcadores como [SEU NOME]
    textos = cfg["assunto"] + cfg["remetente_nome"] + cfg.get("link_video", "")
    for arq in [ARQ_MENSAGEM] + ([ARQ_MENSAGEM_FOLLOWUP] if cfg.get("followup", {}).get("ativo") else []):
        with open(arq, encoding="utf-8") as f:
            textos += f.read()
    pendencias = sorted(set(re.findall(r"\[[A-ZÁÉÍÓÚÂÊÔÃÕÇ /]{3,}\]", textos)))
    if pendencias:
        sys.exit("ERRO: preencha antes de enviar, em mensagem.txt / mensagem_followup.txt / config.json: "
                 + ", ".join(pendencias))

    if os.environ.get("ROBO_RETOMAR") == "1" and estado.get("pausado"):
        log(f"Retomando após pausa ({estado['pausado']}).")
        estado.pop("pausado", None)
        estado["retomado_em"] = Registros.agora()

    tempo_max = float(os.environ.get("ROBO_MINUTOS_MAX", cfg["minutos_max_por_execucao"])) * 60
    inicio_exec = time.monotonic()
    ultimo_imap = None  # lê a caixa logo no início, antes de qualquer envio
    n_exec = 0
    erros_seguidos = 0
    pausa_taxa = float(cfg.get("pausa_taxa_retorno", 0.05))
    pausa_min = int(cfg.get("pausa_minimo_envios", 20))

    try:
        verificar_dominios(contatos, reg)
        log(f"Pendentes: {len(pendentes())} | enviados: {len(reg.enviados)} | follow-ups: {len(reg.followups)} "
            f"| respostas: {len(reg.respondidos)} | limite de hoje: "
            f"{limite_do_dia(cfg, contatos, reg.enviados, datetime.now(timezone.utc))}")

        while time.monotonic() - inicio_exec < tempo_max:
            agora = datetime.now(timezone.utc)

            if ultimo_imap is None or time.monotonic() - ultimo_imap > 1800:  # caixa de entrada a cada 30 min
                processar_caixa(usuario, senha, cfg, estado, reg, por_hash)
                ultimo_imap = time.monotonic()

            # pausa automática por excesso de retornos
            n_env, n_ret = taxa_retorno(estado, reg)
            if not estado.get("pausado") and n_env >= pausa_min and n_ret / n_env > pausa_taxa:
                estado["pausado"] = (f"taxa de retorno de {n_ret / n_env:.1%} ({n_ret} de {n_env}) "
                                     f"acima de {pausa_taxa:.0%} em {agora.astimezone(TZ_BR):%d/%m %H:%M}")
            if estado.get("pausado"):
                log(f"ROBÔ PAUSADO: {estado['pausado']}. Revise a lista e use 'Retomar após pausa'.")
                break

            fila = pendentes()
            devidos = followups_devidos(contatos, reg, agora, cfg)
            if not fila and not devidos:
                log("Nada a enviar: todos já receberam (e os follow-ups estão em dia).")
                break

            # limite do dia (janela móvel de 24h, somando 1º e-mail + follow-up)
            corte = (agora - timedelta(hours=24)).isoformat(timespec="seconds")
            ultimas_24h = sum(1 for ts in list(reg.enviados.values()) + list(reg.followups.values()) if ts >= corte)
            limite_hoje = limite_do_dia(cfg, contatos, reg.enviados, agora)
            if ultimas_24h >= limite_hoje:
                log(f"Limite do dia atingido ({ultimas_24h}/{limite_hoje}). Encerrando.")
                break

            ultimo = estado.get("ultimo_envio_utc")
            if ultimo:
                espera = intervalo - (agora - datetime.fromisoformat(ultimo)).total_seconds()
                if espera > 0:
                    time.sleep(min(espera, max(0, tempo_max - (time.monotonic() - inicio_exec))))
                    continue

            # follow-ups vencidos têm prioridade; depois, contatos novos
            devidos_abertos = [c for c in devidos if estado_aberto(c["uf"], agora, cfg)]
            if devidos_abertos:
                contato, e_followup = devidos_abertos[0], True
            else:
                contato, e_followup = escolher_proximo(fila, agora, cfg, estado), False
            if contato is None:
                restante_min = (tempo_max - (time.monotonic() - inicio_exec)) / 60
                m = proxima_abertura(fila + devidos, agora, cfg, restante_min)
                if m is None:
                    log("Nenhum estado em horário comercial agora nem até o fim desta execução. Encerrando.")
                    break
                log(f"Fora do horário em todos os estados pendentes. Aguardando {m} min.")
                time.sleep(m * 60)
                continue

            local = agora.astimezone(ZoneInfo(FUSO_POR_UF[contato["uf"]]))
            msg = montar_mensagem(contato, cfg, usuario, followup=e_followup,
                                  msgid_original=reg.msgid_original.get(contato["hash"]))
            try:
                enviar(msg, usuario, senha, cfg)
            except (smtplib.SMTPAuthenticationError, FalhaLogin) as ex:
                log(f"ERRO de login no Gmail ({ex}). Confira os segredos EMAIL_USUARIO e EMAIL_SENHA_APP "
                    f"(senha de app de 16 letras, da MESMA conta do EMAIL_USUARIO). Encerrando.")
                break
            except smtplib.SMTPRecipientsRefused:
                reg.add_falha(contato["hash"], "recusado")
                log(f"Endereço recusado, pulando: {mascarar(contato['email'])} ({contato['cidade']}/{contato['uf']})")
                estado["ultimo_envio_utc"] = agora.isoformat(timespec="seconds")
                continue
            except (smtplib.SMTPDataError, smtplib.SMTPSenderRefused) as ex:
                texto = str(ex).lower()
                if "5.4.5" in texto or "limit" in texto or "quota" in texto:
                    log("O provedor informou que o limite diário de envio foi atingido. Encerrando.")
                    break
                erros_seguidos += 1
                log(f"Erro no envio ({ex}). Tentativa {erros_seguidos}/5.")
                if erros_seguidos >= 5:
                    break
                time.sleep(intervalo)
                continue
            except Exception as ex:
                erros_seguidos += 1
                log(f"Erro de conexão ({type(ex).__name__}: {ex}). Tentativa {erros_seguidos}/5.")
                if erros_seguidos >= 5:
                    break
                time.sleep(intervalo)
                continue

            erros_seguidos = 0
            if e_followup:
                reg.add_followup(contato["hash"], msg["Message-ID"])
            else:
                reg.add_enviado(contato["hash"], msg["Message-ID"])
            estado["ultimo_envio_utc"] = agora.isoformat(timespec="seconds")
            salvar_json(ARQ_ESTADO, estado)
            n_exec += 1
            tipo = "FOLLOW-UP" if e_followup else ("capital" if contato["capital"] else "interior")
            log(f"#{len(reg.enviados) + len(reg.followups)} enviado → {contato['regiao']} | {tipo} | "
                f"{contato['cidade']}/{contato['uf']} | {local:%H:%M} local | {mascarar(contato['email'])}")
            if n_exec % int(cfg.get("salvar_a_cada", 5)) == 0:
                salvar_progresso_git(f"{len(reg.enviados)} enviados")
    finally:
        processar_caixa(usuario, senha, cfg, estado, reg, por_hash)
        talvez_enviar_resumo(cfg, estado, reg, contatos, usuario, senha,
                             forcar=os.environ.get("ROBO_IGNORAR_HORARIO") == "1")
        salvar_json(ARQ_ESTADO, estado)
        salvar_progresso_git(f"{len(reg.enviados)} enviados (fim da execução)")
        log(f"Fim. Enviados nesta execução: {n_exec}. Pendentes: {len(pendentes())}.")


if __name__ == "__main__":
    main()
