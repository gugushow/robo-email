#!/usr/bin/env python3
"""
Cifra a sua lista de contatos para poder subir ao GitHub sem expor os e-mails.

Uso (no seu computador, dentro da pasta do robô):
    pip install cryptography openpyxl
    python ferramentas/cifrar.py minha_lista.xlsx      (ou .csv)

Gera:
    dados/contatos.csv.enc  -> suba este arquivo ao GitHub
    chave.txt               -> NÃO suba. Copie o conteúdo para o segredo CHAVE_LISTA do GitHub.
Rodar de novo com uma lista nova reaproveita a mesma chave (chave.txt).
"""
import csv
import io
import os
import sys

from cryptography.fernet import Fernet

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def ler_planilha(caminho):
    if caminho.lower().endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        ws = load_workbook(caminho, read_only=True, data_only=True).active
        saida = io.StringIO()
        w = csv.writer(saida, delimiter=";")
        for linha in ws.iter_rows(values_only=True):
            if any(v not in (None, "") for v in linha):
                w.writerow(["" if v is None else str(v) for v in linha])
        return saida.getvalue().encode("utf-8")
    with open(caminho, "rb") as f:
        return f.read()


def main():
    if len(sys.argv) != 2:
        sys.exit("Uso: python ferramentas/cifrar.py minha_lista.xlsx")
    arq_chave = os.path.join(BASE, "chave.txt")
    if os.path.exists(arq_chave):
        chave = open(arq_chave).read().strip().encode()
    else:
        chave = Fernet.generate_key()
        with open(arq_chave, "w") as f:
            f.write(chave.decode())
    dados = ler_planilha(sys.argv[1])
    os.makedirs(os.path.join(BASE, "dados"), exist_ok=True)
    destino = os.path.join(BASE, "dados", "contatos.csv.enc")
    with open(destino, "wb") as f:
        f.write(Fernet(chave).encrypt(dados))
    print(f"Lista cifrada em: {destino}")
    print("\nCopie a linha abaixo para o segredo CHAVE_LISTA no GitHub (Settings > Secrets and variables > Actions):\n")
    print(chave.decode())


if __name__ == "__main__":
    main()
