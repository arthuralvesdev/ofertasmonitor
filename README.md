# OfertasMonitor 🛒⚡

Sistema de alta confiabilidade para monitoramento automático de grupos e canais de ofertas no **Telegram**, com filtros por produto, teto de preço, deduplicação inteligente e alertas privados com botões interativos.

---

## 🏗️ Como Funciona a Arquitetura

```text
Canais / Grupos de Ofertas
          │
          │ Protocolo MTProto (sua conta autenticada)
          ▼
Telethon Client (Monitor)
          │
          ▼
Fila de Entrada Persistente (SQLite WAL)
          │
          ▼
Processador Assíncrono (OfertasMonitor)
  ├── 1. Extração de URLs canônicas (remove parâmetros de rastreamento utm_*, fbclid)
  ├── 2. Extração de preços em centavos (à vista, PIX, de/por, proteção contra parcelas)
  ├── 3. Normalização de tokens de hardware (ex: "7800 X3D" -> "7800x3d", "2 TB" -> "2tb")
  ├── 4. Matching com produtos monitorados e checagem de palavras ignoradas
  ├── 5. Filtro de teto de preço máximo
  └── 6. Deduplicação em janela de 24h (fingerprint SHA-256 de oferta e detecção de queda de preço)
          │
          ▼
Fila de Notificações (Outbox)
          │
          ▼
Telegram Bot API (Mensagem Privada para Você)
  ├── 🛒 [ABRIR OFERTA] (Link direto sem rastreamento)
  └── 🚫 [IGNORAR ESTA OFERTA] (Marca no banco e evita novos alertas)
```

### Por que esta solução?
* **Sem limites da Bot API na leitura:** Um bot comum do Telegram **não consegue** ler mensagens de grupos/canais onde ele não é membro administrador. O OfertasMonitor utiliza a sua conta pessoal através da **Telegram Client API (MTProto com Telethon)** para ouvir passivamente suas fontes.
* **Privacidade e Comandos via Bot:** O gerenciamento (`/add`, `/list`, etc.) e os alertas são feitos através de um **Bot oficial**, garantindo interface limpa, botões inline e total segurança.
* **Baixo consumo e sem overengineering:** Sem n8n, sem Redis, sem RabbitMQ. Utiliza apenas **Python assíncrono (asyncio)** e **SQLite em modo WAL** em um único container leve.

---

## 🚀 Como Hospedar no Ubuntu Server com Docker

### 1. Pré-requisitos
No seu servidor Ubuntu:
```bash
sudo apt update && sudo apt install -y git docker.io docker-compose-v2
```

### 2. Clonar o repositório
```bash
git clone <seu-repositorio> ofertasmonitor
cd ofertasmonitor
```

### 3. Configurar as credenciais (.env)
Copie o modelo de ambiente:
```bash
cp .env.example .env
nano .env
```

Preencha os campos obrigatórios:
* `TELEGRAM_API_ID` e `TELEGRAM_API_HASH`: Obtenha gratuitamente em [my.telegram.org](https://my.telegram.org) acessando **API development tools**.
* `TELEGRAM_BOT_TOKEN`: Crie um bot no Telegram falando com [@BotFather](https://t.me/BotFather) (`/newbot`).
* `ADMIN_TELEGRAM_USER_ID`: Seu ID de usuário no Telegram (descubra enviando mensagem para [@userinfobot](https://t.me/userinfobot)). Apenas você terá acesso ao bot.

---

## 🔐 Autenticação Inicial da Conta (MTProto)

A sessão do Telegram precisa ser autorizada uma única vez para gerar o arquivo seguro de sessão.

Execute o script interativo de login:

### Opção A (Direto com Python no servidor ou máquina local):
```bash
pip install -e .
python -m scripts.auth_telethon
```

### Opção B (Usando Docker temporário interativo):
```bash
docker compose run --rm -it ofertasmonitor python -m scripts.auth_telethon
```

O script irá:
1. Pedir seu número de telefone (com DDI e DDD, ex: `+5511999998888`);
2. Pedir o código de verificação recebido no Telegram;
3. Pedir sua senha de 2FA (se habilitada);
4. Gravar o arquivo de sessão em `./data/telethon_user.session`;
5. Listar os canais e grupos aos quais sua conta tem acesso, com seus respectivos `chat_id`.

> ⚠️ **Segurança:** O arquivo `./data/telethon_user.session` contém sua chave de autorização. Nunca compartilhe nem envie este arquivo para o Git.

---

## 🐳 Subir o Serviço 24/7

Inicie o container em background:
```bash
docker compose up -d --build
```

Verifique os logs de execução:
```bash
docker compose logs -f ofertasmonitor
```

O container está configurado com `restart: unless-stopped` e voltará a rodar automaticamente sempre que o servidor reiniciar.

Se a conexão de monitoramento do Telegram cair, o serviço tenta restabelecê-la automaticamente. Alertas com falhas temporárias de envio ficam na fila para uma nova tentativa.

---

## 📱 Comandos no Telegram Privado

Na conversa privada com o bot, envie `/menu` ou `/start`. Use **Adicionar monitor** para cadastrar um produto e **Fontes** para consultar os canais ativos. Em **Meus monitores**, toque no nome do produto para pausar ou reativar alertas, alterar o teto de preço ou consultar estatísticas.

Nos alertas, **Ver monitor** abre o monitor correspondente sem alterar a mensagem. **Ignorar** remove apenas essa ação: os links de compra e da mensagem original continuam disponíveis.

| Comando | Descrição | Exemplo |
|---|---|---|
| `/menu` | Abre o menu interativo | `/menu` |
| `/add` | Inicia o cadastro guiado | `/add` |
| `/cancel` | Cancela o cadastro em andamento | `/cancel` |
| `/help` | Mostra a lista de comandos | `/help` |
| `/add "<produto>" [preco]` | Cadastra um novo produto monitorado | `/add "Ryzen 7 7800X3D" 2200` |
| `/add "SSD NVMe 2TB" 700` | Monitora SSD de 2TB até R$ 700 | `/add "SSD NVMe 2TB" 700` |
| `/list` | Lista todos os monitores ativos e pausados | `/list` |
| `/show <id>` | Exibe detalhes, palavras-chave e filtros | `/show 1` |
| `/remove <id>` | Exclui permanentemente um monitor | `/remove 1` |
| `/pause <id>` | Pausa os alertas temporariamente | `/pause 1` |
| `/resume <id>` | Reativa os alertas do monitor | `/resume 1` |
| `/stats <id>` | Estatísticas de menor preço, média e grupos | `/stats 1` |
| `/words <id> p1, p2` | Define palavras obrigatórias específicas | `/words 1 nvme, 2tb` |
| `/ignore <id> p1, p2` | Define palavras a ignorar (exclusões) | `/ignore 1 case, adaptador, usado` |
| `/sources` | Lista os canais/grupos na allowlist | `/sources` |
| `/addsource <id> <nome>` | Adiciona grupo à lista monitorada | `/addsource -10012345678 Promos` |
| `/rmsource <id>` | Desativa um grupo monitorado | `/rmsource -10012345678` |

Somente fontes ativas na allowlist são monitoradas. Se nenhuma estiver ativa, nenhum canal ou grupo será captado.

---

## 🧠 Deduplicação e Inteligência de Preços

Alertas de produto exigem que o produto monitorado apareça no título do anúncio, com preço e link de compra. Uma menção na conversa ou na lista de compatibilidade de outro produto não basta. Cupons avulsos continuam sendo tratados pelos monitores de cupons.

Alertas de canais e supergrupos incluem o botão **Abrir mensagem original**, que leva à publicação que disparou o alerta. Abra o link com uma conta do Telegram que tenha acesso à origem. Grupos básicos não oferecem esse tipo de link.

Uma mesma publicação de produto gera no máximo um alerta. Quando vários monitores passam pelos filtros, o primeiro cadastrado entre eles fica com o registro no histórico.

1. **Repostagens Ignoradas:** Se o Grupo A, Grupo B e Grupo C publicarem a mesma promoção do Ryzen 7800X3D por R$ 2.199 nas últimas 24 horas, você receberá **apenas 1 notificação**. As outras 2 serão registradas no histórico como ocorrências (sightings).
2. **Alertas de Preço:** Quando uma oferta que chegou sem preço reaparece com preço, o bot envia um novo alerta. Se o preço já era conhecido e cair, o bot envia **📉 QUEDA DE PREÇO DETECTADA!**
3. **Proteção contra Parcelas:** Ofertas anunciadas como `10x de R$ 239,90` ou `12x R$ 199,00` não são confundidas com ofertas de R$ 239 ou R$ 199.
4. **URLs Limpas:** Parâmetros promocionais como `utm_source`, `fbclid` e tags de tracking são removidos para criar links canônicos limpos.

---

## 💾 Backup Atômico do Banco de Dados

Para realizar um backup limpo do SQLite sem parar o serviço:
```bash
docker compose exec ofertasmonitor python -m scripts.backup_db
```
Os backups gerados com `VACUUM INTO` serão salvos em `./data/backups/`, mantendo rotação automática dos 7 mais recentes.

---

## 🧪 Execução de Testes Unitários e de Integração

O projeto conta com suite completa de testes automatizados:
```bash
pytest -v
```
São testados:
* Carregamento de configurações e Docker secrets;
* CRUD e isolamento do SQLite com WAL;
* Normalização e tokenização de termos de hardware;
* Extração de moedas em formato BRL, cupons e lojas;
* Algoritmo de matching e rejeição de exclusões;
* Ciclo de vida da deduplicação (Nova, Repetida, Queda de Preço);
* Enfileiramento no Inbox e despacho seguro no Outbox.
