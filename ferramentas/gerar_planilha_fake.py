#!/usr/bin/env python3
"""
Gera uma planilha FAKE de transportadoras (todas as regiões, capitais e interior) para testar o robô.

Uso:
    python ferramentas/gerar_planilha_fake.py
        -> e-mails terminados em ".invalid" (domínio reservado: nunca chega a ninguém).
           Serve para a SIMULAÇÃO. Num envio real, o Gmail recusa e o robô só marca como falha.

    python ferramentas/gerar_planilha_fake.py --email-teste voce@gmail.com
        -> usa "voce+sp-campinas-1@gmail.com" etc. Todos chegam na SUA caixa de entrada,
           então dá para ver o envio real acontecendo, na ordem certa.

Gera planilha_fake.xlsx (e planilha_fake.csv) na pasta do robô.
"""
import argparse
import csv
import os
import re
import unicodedata

from openpyxl import Workbook

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# UF: [capital, cidades do interior...]  (a população é buscada no IBGE pelo próprio robô)
CIDADES = {
    "SP": ["São Paulo", "Guarulhos", "Campinas", "São Bernardo do Campo", "Ribeirão Preto",
           "Sorocaba", "Santos", "Bauru", "Presidente Prudente"],
    "RJ": ["Rio de Janeiro", "Duque de Caxias", "Nova Iguaçu", "Campos dos Goytacazes", "Volta Redonda"],
    "MG": ["Belo Horizonte", "Uberlândia", "Contagem", "Juiz de Fora", "Montes Claros", "Uberaba"],
    "ES": ["Vitória", "Serra", "Vila Velha", "Linhares"],
    "PR": ["Curitiba", "Londrina", "Maringá", "Ponta Grossa", "Cascavel"],
    "SC": ["Florianópolis", "Joinville", "Blumenau", "Itajaí", "Chapecó"],
    "RS": ["Porto Alegre", "Caxias do Sul", "Canoas", "Pelotas", "Passo Fundo"],
    "MT": ["Cuiabá", "Várzea Grande", "Rondonópolis", "Sinop"],
    "MS": ["Campo Grande", "Dourados", "Três Lagoas"],
    "GO": ["Goiânia", "Aparecida de Goiânia", "Anápolis", "Rio Verde"],
    "DF": ["Brasília"],
    "BA": ["Salvador", "Feira de Santana", "Vitória da Conquista"],
    "SE": ["Aracaju", "Nossa Senhora do Socorro"],
    "AL": ["Maceió", "Arapiraca"],
    "PE": ["Recife", "Jaboatão dos Guararapes", "Caruaru", "Petrolina"],
    "PB": ["João Pessoa", "Campina Grande"],
    "RN": ["Natal", "Mossoró"],
    "CE": ["Fortaleza", "Caucaia", "Juazeiro do Norte"],
    "PI": ["Teresina", "Parnaíba"],
    "MA": ["São Luís", "Imperatriz"],
    "PA": ["Belém", "Ananindeua", "Santarém", "Marabá"],
    "AP": ["Macapá"],
    "AM": ["Manaus"],
    "RR": ["Boa Vista"],
    "RO": ["Porto Velho", "Ji-Paraná"],
    "AC": ["Rio Branco", "Cruzeiro do Sul"],
    "TO": ["Palmas", "Araguaína"],
}
PREFIXOS = ["Transportes", "Rodoviário", "Logística", "Expresso", "Cargas", "TransLog"]
NOMES = ["Horizonte", "Estrela", "Rota Certa", "Aliança", "Bandeirante", "Veloz", "Fênix",
         "Ponte Forte", "Caminho Real", "Sertão", "Litoral", "Planalto", "Boa Viagem", "Trilha"]
CONTATOS = ["Ana", "Carlos", "Fernanda", "João", "Mariana", "Paulo", "Renata", "Ricardo", ""]


def slug(t):
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--email-teste", help="seu Gmail, para receber os testes (usa o truque do +)")
    args = ap.parse_args()

    linhas, n = [], 0
    for uf, cidades in CIDADES.items():
        for i, cidade in enumerate(cidades):
            qtd = 3 if i == 0 and uf in ("SP", "RJ", "MG") else (2 if i == 0 else 1)  # capitais com mais empresas
            for k in range(1, qtd + 1):
                empresa = f"{PREFIXOS[n % len(PREFIXOS)]} {NOMES[n % len(NOMES)]} {cidade.split()[0]} (FAKE)"
                if args.email_teste:
                    usuario, dominio = args.email_teste.split("@")
                    email = f"{usuario}+{uf.lower()}-{slug(cidade)}-{k}@{dominio}"
                else:
                    email = f"contato{k}@{slug(empresa)}-{n}.invalid"
                linhas.append([empresa, email, cidade, uf, CONTATOS[n % len(CONTATOS)]])
                n += 1

    cab = ["empresa", "email", "cidade", "uf", "contato"]
    wb = Workbook()
    ws = wb.active
    ws.title = "contatos"
    ws.append(cab)
    for l in linhas:
        ws.append(l)
    for col, larg in zip("ABCDE", (48, 58, 26, 5, 12)):
        ws.column_dimensions[col].width = larg
    wb.save(os.path.join(BASE, "planilha_fake.xlsx"))
    with open(os.path.join(BASE, "planilha_fake.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(cab)
        w.writerows(linhas)
    print(f"{len(linhas)} contatos fake gerados em planilha_fake.xlsx e planilha_fake.csv")


if __name__ == "__main__":
    main()
