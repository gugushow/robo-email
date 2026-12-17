#!/usr/bin/env python3
"""
Robô de envio de e-mails para transportadoras — um e-mail por vez, com intervalo fixo.

Ordem de envio:
  1. Região (ordem definida em config.json; começa pelo Sudeste).
  2. Dentro da região, intercala CAPITAL e INTERIOR (capital, interior, capital, interior...),
     cada grupo ordenado da cidade mais populosa para a menos populosa.
  3. Só envia para um estado quando, NO FUSO DAQUELE ESTADO, estiver dentro do horário
     configurado (padrão 07:00 às 18:00, segunda a sexta).

Cada contato recebe no máximo UM e-mail. O progresso fica salvo em dados/enviados.txt
(apenas um "hash" do e-mail, para a lista não ficar exposta).
"""
import argparse
import csv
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
ARQ_LISTA_CIFRADA = os.path.join(DADOS, "contatos.csv.enc")
ARQ_LISTA_ABERTA = os.path.join(BASE, "contatos.csv")  # só para uso local, nunca suba ao GitHub
ARQ_ENVIADOS = os.path.join(DADOS, "enviados.txt")
ARQ_DESCADASTRO = os.path.join(DADOS, "descadastrados.txt")
ARQ_FALHAS = os.path.join(DADOS, "falhas.txt")
ARQ_ESTADO = os.path.join(DADOS, "estado.json")
ARQ_POPULACAO = os.path.join(DADOS, "populacao.json")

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


# ---------------------------------------------------------------- e-mail
class Padrao(dict):
    def __missing__(self, k):
        return ""


def montar_mensagem(c, cfg, usuario):
    with open(ARQ_MENSAGEM, encoding="utf-8") as f:
        corpo = f.read()
    campos = Padrao(empresa=c["empresa"] or "equipe", cidade=c["cidade"], uf=c["uf"],
                    contato=c["contato"] or "", saudacao=f"Olá, {c['contato']}" if c["contato"] else "Olá")
    msg = EmailMessage()
    msg["From"] = email.utils.formataddr((cfg["remetente_nome"], usuario))
    msg["To"] = c["email"]
    msg["Subject"] = cfg["assunto"].format_map(campos)
    msg["Date"] = email.utils.formatdate(localtime=False)
    msg["Message-ID"] = email.utils.make_msgid(domain=usuario.split("@")[-1])
    if cfg.get("responder_para"):
        msg["Reply-To"] = cfg["responder_para"]
    # Botão "Cancelar inscrição" do Gmail/Outlook: envia um e-mail com assunto SAIR para você.
    msg["List-Unsubscribe"] = f"<mailto:{usuario}?subject=SAIR>"
    rodape = ("\n\n--\nSe não quiser receber novos contatos, responda este e-mail com a palavra SAIR "
              "no assunto e seu endereço será removido da lista.")
    msg.set_content(corpo.format_map(campos).strip() + rodape)
    return msg


def enviar(msg, usuario, senha, cfg):
    contexto = ssl.create_default_context()
    with smtplib.SMTP_SSL(cfg["smtp_servidor"], cfg["smtp_porta"], context=contexto, timeout=60) as s:
        s.login(usuario, senha)
        s.send_message(msg)


def verificar_descadastros(usuario, senha, cfg, descadastrados):
    """Lê a caixa de entrada procurando respostas com 'SAIR' / 'descadastrar' e bloqueia o remetente."""
    novos = 0
    try:
        with imaplib.IMAP4_SSL(cfg["imap_servidor"], timeout=60) as m:
            m.login(usuario, senha)
            m.select("INBOX", readonly=True)
            desde = (datetime.now() - timedelta(days=cfg.get("imap_dias", 30))).strftime("%d-%b-%Y")
            ids = set()
            for criterio in ('SUBJECT "SAIR"', 'SUBJECT "descadastr"', 'BODY "descadastr"',
                             'SUBJECT "unsubscribe"', 'SUBJECT "remover"'):
                typ, data = m.search(None, f'(SINCE {desde} {criterio})')
                if typ == "OK" and data and data[0]:
                    ids.update(data[0].split())
            for i in ids:
                typ, data = m.fetch(i, "(BODY.PEEK[HEADER.FIELDS (FROM)])")
                if typ != "OK" or not data or not data[0]:
                    continue
                remetente = email.utils.parseaddr(data[0][1].decode(errors="ignore").split(":", 1)[-1])[1]
                if remetente and remetente.lower() != usuario.lower():
                    h = hash_email(remetente)
                    if h not in descadastrados:
                        descadastrados[h] = datetime.now(timezone.utc).isoformat(timespec="seconds")
                        anexar(ARQ_DESCADASTRO, f"{h};{descadastrados[h]}")
                        novos += 1
        if novos:
            log(f"{novos} novo(s) pedido(s) de descadastro registrado(s).")
    except Exception as ex:
        log(f"AVISO: não foi possível ler a caixa de entrada para descadastros ({ex}).")
    return novos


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
    args = ap.parse_args()

    cfg = carregar_json(ARQ_CONFIG, None)
    os.makedirs(DADOS, exist_ok=True)
    contatos = carregar_contatos()
    preencher_populacao(contatos)

    enviados = ler_hashes(ARQ_ENVIADOS)
    descadastrados = ler_hashes(ARQ_DESCADASTRO)
    falhas = ler_hashes(ARQ_FALHAS)
    estado = carregar_json(ARQ_ESTADO, {})

    def pendentes():
        return [c for c in contatos if c["hash"] not in enviados
                and c["hash"] not in descadastrados and c["hash"] not in falhas]

    intervalo = int(cfg["intervalo_segundos"])

    # ---------- modo simulação: mostra a fila sem enviar nada
    if args.simular:
        t = (datetime.fromisoformat(args.inicio).replace(tzinfo=timezone.utc)
             if args.inicio else datetime.now(timezone.utc))
        fila, est, ja = pendentes(), json.loads(json.dumps(estado)), set()
        print(f"\nSimulação a partir de {t:%Y-%m-%d %H:%M} UTC — {len(fila)} pendentes\n")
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
    usuario = os.environ.get("EMAIL_USUARIO", "").strip()
    senha = os.environ.get("EMAIL_SENHA_APP", "").replace(" ", "").strip()
    if not usuario or not senha:
        sys.exit("ERRO: defina EMAIL_USUARIO e EMAIL_SENHA_APP (segredos do GitHub ou variáveis de ambiente).")

    # trava de segurança: não envia enquanto o texto tiver marcadores como [SEU NOME]
    with open(ARQ_MENSAGEM, encoding="utf-8") as f:
        textos = f.read() + cfg["assunto"] + cfg["remetente_nome"]
    pendencias = sorted(set(re.findall(r"\[[A-ZÁÉÍÓÚÂÊÔÃÕÇ /]{3,}\]", textos)))
    if pendencias:
        sys.exit("ERRO: preencha antes de enviar, em mensagem.txt / config.json: " + ", ".join(pendencias))

    tempo_max = float(os.environ.get("ROBO_MINUTOS_MAX", cfg["minutos_max_por_execucao"])) * 60
    inicio_exec = time.monotonic()
    ultimo_imap = 0.0
    enviados_nesta_execucao = 0
    erros_seguidos = 0
    log(f"Pendentes: {len(pendentes())} | já enviados: {len(enviados)} | descadastrados: {len(descadastrados)} "
        f"| limite de hoje: {limite_do_dia(cfg, contatos, enviados, datetime.now(timezone.utc))}")

    while time.monotonic() - inicio_exec < tempo_max:
        agora = datetime.now(timezone.utc)

        # pedidos de descadastro (a cada 30 min)
        if time.monotonic() - ultimo_imap > 1800:
            verificar_descadastros(usuario, senha, cfg, descadastrados)
            ultimo_imap = time.monotonic()

        fila = pendentes()
        if not fila:
            log("Todos os contatos já receberam o e-mail. Campanha concluída! 🎉")
            break

        # limite diário (janela móvel de 24h — o Gmail gratuito permite ~500/dia)
        corte = (agora - timedelta(hours=24)).isoformat(timespec="seconds")
        ultimas_24h = sum(1 for ts in enviados.values() if ts >= corte)
        limite_hoje = limite_do_dia(cfg, contatos, enviados, agora)
        if ultimas_24h >= limite_hoje:
            log(f"Limite do dia atingido ({ultimas_24h}/{limite_hoje}). Encerrando.")
            break

        # respeita o intervalo desde o último envio (inclusive entre execuções)
        ultimo = estado.get("ultimo_envio_utc")
        if ultimo:
            espera = intervalo - (agora - datetime.fromisoformat(ultimo)).total_seconds()
            if espera > 0:
                time.sleep(min(espera, max(0, tempo_max - (time.monotonic() - inicio_exec))))
                continue

        contato = escolher_proximo(fila, agora, cfg, estado)
        if contato is None:
            restante_min = (tempo_max - (time.monotonic() - inicio_exec)) / 60
            m = proxima_abertura(fila, agora, cfg, restante_min)
            if m is None:
                log("Nenhum estado em horário comercial agora nem até o fim desta execução. Encerrando.")
                break
            log(f"Fora do horário em todos os estados pendentes. Aguardando {m} min.")
            time.sleep(m * 60)
            continue

        local = agora.astimezone(ZoneInfo(FUSO_POR_UF[contato["uf"]]))
        tipo = "capital" if contato["capital"] else "interior"
        try:
            enviar(montar_mensagem(contato, cfg, usuario), usuario, senha, cfg)
        except smtplib.SMTPAuthenticationError as ex:
            log(f"ERRO de login no e-mail ({ex.smtp_code}). Confira EMAIL_USUARIO e a senha de app. Encerrando.")
            break
        except smtplib.SMTPRecipientsRefused:
            falhas[contato["hash"]] = agora.isoformat(timespec="seconds")
            anexar(ARQ_FALHAS, f"{contato['hash']};{falhas[contato['hash']]};recusado")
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
        ts = agora.isoformat(timespec="seconds")
        enviados[contato["hash"]] = ts
        anexar(ARQ_ENVIADOS, f"{contato['hash']};{ts}")
        estado["ultimo_envio_utc"] = ts
        salvar_json(ARQ_ESTADO, estado)
        enviados_nesta_execucao += 1
        log(f"#{len(enviados)} enviado → {contato['regiao']} | {tipo} | {contato['cidade']}/{contato['uf']} "
            f"| {local:%H:%M} local | {mascarar(contato['email'])}")

        if enviados_nesta_execucao % int(cfg.get("salvar_a_cada", 5)) == 0:
            salvar_progresso_git(f"{len(enviados)} enviados")

    salvar_json(ARQ_ESTADO, estado)
    salvar_progresso_git(f"{len(enviados)} enviados (fim da execução)")
    log(f"Fim. Enviados nesta execução: {enviados_nesta_execucao}. Pendentes: {len(pendentes())}.")


if __name__ == "__main__":
    main()
