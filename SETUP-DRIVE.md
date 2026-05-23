# Setup do Google Drive

Como ligar o `scripts/download_drive.py` ao seu Google Drive. Esse passo é **opcional** — se você só vai jogar arquivos manualmente em `aulas-brutas/`, pula essa configuração.

## Setup (uma vez só)

### 1. Cria projeto no Google Cloud

1. Acessa https://console.cloud.google.com/
2. Topo da página → **Select a project** → **New Project**
3. Nome: `cortador-de-aulas` (ou qualquer outro)
4. Cria e seleciona o projeto

### 2. Ativa a Drive API

1. Menu lateral → **APIs & Services** → **Library**
2. Busca **Google Drive API** → clica → **Enable**

### 3. Configura o OAuth Consent Screen

1. Menu lateral → **APIs & Services** → **OAuth consent screen**
2. **User type:** marca **External** (não Internal, mesmo que pareça mais seguro — Internal só funciona com Google Workspace pago)
3. Preenche o mínimo: nome do app, seu email, email de contato
4. **Scopes** → pode pular (Next)
5. **Test users** → adiciona seu email do Gmail aqui (importante)
6. Salva tudo

### 4. Cria as credenciais

1. Menu lateral → **APIs & Services** → **Credentials**
2. **+ CREATE CREDENTIALS** → **OAuth client ID**
3. **Application type:** **Desktop app**
4. Nome: `desktop`
5. Cria → baixa o JSON → **renomeia pra `credentials.json`** → coloca na raiz do projeto

### 5. Confere

Na raiz do projeto deve ter:
```
credentials.json   ← você acabou de colocar
```

Esse arquivo **não deve ir pro git**. O `.gitignore` já tá configurado pra ignorar.

## Primeiro uso

```bash
python scripts/download_drive.py --file-id 1AbC...XyZ
```

Na primeira vez:

1. Abre navegador automaticamente
2. Login com o Gmail (mesmo que você cadastrou como Test User)
3. Aparece tela **"Google hasn't verified this app"** — é normal, o app tá em modo Test
4. Clica em **Advanced** → **Go to [nome do app] (unsafe)**
5. Autoriza acesso ao Drive (readonly)
6. Browser fecha sozinho
7. Terminal salva `token.json` na raiz e começa o download

Da segunda vez em diante, usa o `token.json` direto, sem browser.

## Como achar o file-id de uma aula no Drive

URL típica do Drive:
```
https://drive.google.com/file/d/1Tr-tMCqYqZ-S15dYlmBicyWfCqJsT0MD/view
                                ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^
                                isso aqui é o file-id
```

Pega o trecho entre `/d/` e `/view` e passa pro script:

```bash
python scripts/download_drive.py --file-id 1Tr-tMCqYqZ-S15dYlmBicyWfCqJsT0MD
```

## Como achar o folder-id (baixar pasta inteira)

URL de pasta:
```
https://drive.google.com/drive/folders/1FoLdEr-Id-AqUi-XyZ
                                       ^^^^^^^^^^^^^^^^^^
                                       folder-id
```

```bash
python scripts/download_drive.py --folder-id 1FoLdEr-Id-AqUi-XyZ
```

Baixa todos os vídeos da pasta direto pra `aulas-brutas/<nicho>/`, preservando a hierarquia de subpastas (ver `BATCH.md`).

## Problemas comuns

### `403: access_denied` mesmo após autenticar

Você cadastrou User Type como **Internal**. Tem que ser **External** + adicionar seu email em Test Users. Volta no Consent Screen e corrige.

### `Token has been expired or revoked`

Deleta `token.json` e roda de novo. Vai abrir o browser pra autenticar de novo.

### `quotaExceeded`

Mais que 1.000 requests num minuto. Espera 60s.

### "Aplicativo não verificado" sem botão Advanced

Você esqueceu de se adicionar como Test User. Volta no Consent Screen → Audience → Test Users → adiciona seu email.

## Importante

- `credentials.json` e `token.json` **NUNCA** sobem pro git (já estão no `.gitignore`)
- Esse OAuth é só pra leitura (`drive.readonly`) — o script não consegue deletar nem modificar nada no Drive
- Se quiser revogar o acesso: https://myaccount.google.com/permissions
