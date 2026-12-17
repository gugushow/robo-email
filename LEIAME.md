# Robô de e-mails para transportadoras

Envia **um e-mail por vez, a cada 2 minutos**, pelo Gmail gratuito, rodando no GitHub Actions.

**Recursos:**
- **Follow-up automático:** quem não responder em 5 dias úteis recebe um 2º e-mail curto (`mensagem_followup.txt`), na mesma conversa. Quem respondeu, pediu para sair ou teve o e-mail devolvido **não** recebe o 2º e-mail. Respostas automáticas ("estou de férias") não contam como resposta.
- **Resumo diário no seu e-mail** (por volta das 19h40): quantos e-mails saíram, **quem respondeu (empresa, cidade e e-mail, para você ligar)**, quem pediu para sair e os totais da campanha.
- **Proteção da conta:**
  - antes de enviar, confere se o domínio de cada e-mail existe. Os inexistentes saem da fila sem envio;
  - lê os avisos de "e-mail não entregue" e tira esses endereços da lista;
  - **pausa sozinho** se mais de 5% dos e-mails voltarem. Para retomar depois de revisar a lista: Run workflow → desmarque "Só simular" → marque **"Retomar após pausa"**;
  - aquecimento: 50 e-mails/dia na 1ª semana, 100 na 2ª, 200 na 3ª e 330 depois.

**Como ele escolhe a ordem:**
1. **Região**: Sudeste → Sul → Centro-Oeste → Nordeste → Norte (dá para mudar em `config.json`).
2. **Dentro da região, intercala**: capital, interior, capital, interior... Os dois grupos vão da cidade mais populosa para a menos populosa (população estimada do IBGE, baixada automaticamente).
3. **Fuso de cada estado**: só envia para um estado quando lá forem entre **08:00 e 18:00**, de segunda a sexta, fora dos feriados nacionais. Estados com UTC-4 (MT, MS, AM, RO, RR) começam às 09:00 de Brasília. O Acre (UTC-5) começa às 10:00.
4. Quando a região da vez está fora do horário, o robô usa a próxima região que já esteja aberta, para não ficar parado.

Cada endereço recebe **só um e-mail**. Quem responder com **SAIR** no assunto (ou clicar em "Cancelar inscrição" no Gmail) entra na lista de bloqueio automaticamente.

---

## Passo a passo

### 1. Prepare o Gmail
Use, de preferência, **uma conta só para isso**. Se alguém marcar como spam, sua conta principal não é afetada.

1. Ative a **verificação em duas etapas**: myaccount.google.com → Segurança.
2. Crie uma **senha de app**: myaccount.google.com/apppasswords → nome "robo" → copie a senha de 16 letras.

### 2. Prepare a planilha
Precisa ter, no mínimo, as colunas **email**, **cidade** e **uf**. As colunas **empresa** e **contato** (nome da pessoa) são opcionais, mas personalizam o texto. A coluna **populacao** também é opcional: se ela faltar, o robô usa os dados do IBGE. Veja o `exemplo_contatos.csv`.

A UF pode vir como sigla (SP) ou por extenso (São Paulo). Uma célula pode ter mais de um e-mail. Endereços duplicados são ignorados.

### 3. Cifre a lista (para não expor os e-mails no GitHub)
O repositório precisa ser **público** para o GitHub Actions sair de graça e sem limite de minutos (no privado, são 2.000 min/mês, o que não basta). Por isso a lista sobe **cifrada**.

No seu computador, dentro da pasta do robô:
```
pip install cryptography openpyxl
python ferramentas/cifrar.py minha_lista.xlsx
```
O comando cria `dados/contatos.csv.enc`, que vai para o GitHub, e `chave.txt`, que **não** vai para o GitHub. Também mostra a chave na tela.

> Sem Python no computador? Mande a planilha para o Claude e peça para gerar o `contatos.csv.enc` e a chave.

> **Teste com planilha fake:** o repositório vem com `dados/contatos.csv.enc` contendo 116 transportadoras FAKE (e-mails `.invalid`, que não chegam a ninguém).
> **Para a lista real, gere SEMPRE uma chave nova no seu computador** (rode `cifrar.py` numa pasta sem `chave.txt`) e cole direto no segredo `CHAVE_LISTA`. Nunca escreva a chave em arquivos do repositório, chats ou e-mails.

### 4. Crie o repositório no GitHub
1. github.com → **New repository** → nome `robo-email` → **Public** → Create.
2. **Add file → Upload files** → arraste: `robo.py`, `config.json`, `mensagem.txt`, `requirements.txt`, `.gitignore`, `LEIAME.md` e as pastas `dados` e `ferramentas`. **Não** suba `contatos.csv`, a planilha original nem o `chave.txt`.
3. Para o agendamento, use **Add file → Create new file**, digite o nome `.github/workflows/disparo.yml` e cole o conteúdo do arquivo `disparo.yml`. A pasta começa com ponto e o navegador às vezes não a envia pelo arrastar.

### 5. Cadastre os segredos
No repositório: **Settings → Secrets and variables → Actions → New repository secret**

| Nome | Valor |
|---|---|
| `EMAIL_USUARIO` | seu e-mail do Gmail |
| `EMAIL_SENHA_APP` | a senha de app de 16 letras |
| `CHAVE_LISTA` | o conteúdo do `chave.txt` |

### 6. Teste antes de ligar
**Actions → Robô de e-mails → Run workflow** com **"Só simular" marcado**. O log mostra os 60 primeiros envios: horário, região, capital/interior, cidade e população. Nada é enviado.

Para fazer um teste real, coloque na planilha uma linha com o **seu próprio e-mail** (uma cidade grande de SP, para ele sair primeiro) e rode com "Só simular" desmarcado. Assim que o primeiro e-mail chegar, pare em **Cancel workflow**.

### 7. Pronto
A partir daí, ele roda sozinho de segunda a sexta: às 08:00, 13:50 e 19:40 (Brasília). Cada execução dura até 5h45. O progresso é salvo no próprio repositório (`dados/enviados.txt`), então nada é enviado duas vezes.

---

## Ajustes (`config.json`)
| Campo | O que faz |
|---|---|
| `assunto` | Assunto do e-mail. Aceita `{empresa}`, `{cidade}`, `{uf}` |
| `remetente_nome` | Nome que aparece como remetente |
| `intervalo_segundos` | 120 = 2 minutos |
| `limite_diario` | Máximo em 24 h. O Gmail gratuito aceita cerca de 500, então 400 deixa folga |
| `aquecimento_por_semana` | Limite diário semana a semana, contado do 1º envio: `[50, 100, 200, 330]` |
| `followup` | `"ativo"`: liga ou desliga. `"dias_uteis"`: espera antes do 2º e-mail (padrão 5) |
| `resumo` | `"hora"`: a partir de quando o resumo pode sair. `"para"`: outro e-mail para receber (vazio = o próprio remetente) |
| `pausa_taxa_retorno` | Pausa se a taxa de e-mails devolvidos passar disso (0.05 = 5%) |
| `hora_inicio` / `hora_fim` | Janela no horário **local** de cada estado |
| `dias_da_semana` | 0 = segunda … 6 = domingo |
| `feriados` | Datas sem envio (já tem os nacionais de 2026 e 2027) |
| `ordem_regioes` | Ordem das regiões |
| `modo_regioes` | `"sequencial"` termina uma região antes da próxima. `"rodizio"` alterna as regiões a cada e-mail |
| `intercalar` | Proporção capital × interior. Ex.: `{"capitais": 1, "interior": 2}` |

O texto do 1º e-mail fica em `mensagem.txt` e o do follow-up em `mensagem_followup.txt`. Os dois aceitam `{saudacao}`, `{empresa}`, `{cidade}`, `{uf}` e `{contato}`. O rodapé de descadastro é adicionado automaticamente.

**Para trocar a lista:** rode `cifrar.py` de novo e suba o novo `contatos.csv.enc`. Quem já recebeu continua marcado e não recebe de novo.

## Rodar no seu computador (alternativa ao GitHub)
```
pip install -r requirements.txt
# Windows (PowerShell):  $env:EMAIL_USUARIO="voce@gmail.com"; $env:EMAIL_SENHA_APP="xxxx xxxx xxxx xxxx"
# Mac/Linux:            export EMAIL_USUARIO=voce@gmail.com EMAIL_SENHA_APP="xxxx xxxx xxxx xxxx"
python robo.py --simular        # só mostra a ordem
python robo.py                  # envia (deixe o computador ligado)
```
No computador, você pode usar `contatos.csv` aberto na pasta, sem cifrar.

## Boas práticas e cuidados
- **Termos do GitHub:** o GitHub Actions foi feito para automatizar projetos de software. Os termos de uso pedem que ele não seja usado para atividades sem relação com o projeto do repositório. Um robô de e-mail pode ser entendido assim, e o risco é o GitHub desativar o workflow ou o repositório. Se isso acontecer, o mesmo código roda no seu computador (seção acima) ou num servidor gratuito.
- **LGPD:** e-mails corporativos de empresas podem ser usados em prospecção B2B com base no legítimo interesse, desde que a mensagem seja relevante para a empresa, identifique quem envia e ofereça como sair da lista. O robô já faz a parte técnica. Se a lista tiver e-mails pessoais (nome.sobrenome@gmail.com), o cuidado deve ser maior.
- **Entregabilidade:** texto curto, sem anexos e sem vários links. Responda rápido a quem responder. Se muitos e-mails voltarem ou forem marcados como spam, pause e revise a lista.
