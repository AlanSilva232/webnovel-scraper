# Webnovel Scraper → Leitor HTML, EPUB & Audiobook (Volumes de 100 + Tradução PT-BR)

Ferramenta simples de terminal para baixar webnovels a partir do link da página principal, **traduzir automaticamente para PT-BR quando estiver em inglês**, gerar primeiro o **Leitor HTML local** (em volumes de 100 capítulos, pronto para revisar/editar e ouvir na hora no Microsoft Edge), converter para **EPUB** quando quiser e, opcionalmente, gerar **Audiobooks em MP3** com Edge-TTS.

## Instalação (primeira vez)

1. Instale o **Python 3.10+** (se ainda não tiver): baixe em https://www.python.org/downloads/ e **marque a opção "Add python.exe to PATH"** na tela inicial do instalador.
2. Na pasta do projeto, dê dois cliques em `instalar.bat` ou rode no PowerShell:

```powershell
.\instalar.bat
```

O instalador cria o ambiente virtual `.venv` automaticamente e instala todas as dependências de `requirements.txt`.

## Fluxo principal (HTML primeiro → EPUB depois)

### 1. Baixar, traduzir e gerar o Leitor HTML (padrão)

```powershell
.\baixar.bat https://site-da-novel.com/novel/nome-da-novel
```

Ou sem passar o link (ele pede no terminal):

```powershell
.\baixar.bat
```

- Se a novel estiver em **português**, baixa direto sem traduzir.
- Se a novel estiver em **inglês**, traduz automaticamente para **PT-BR** usando Google Tradutor (grátis, sem chave de API).
- Gera automaticamente os arquivos HTML por volume em `output\<Nome da Novel>\Leitor\Vol. 01 (Cap. 001-100).html` (fáceis de abrir no Edge e de editar se quiser corrigir algo).

### 2. Ouvir na hora no Microsoft Edge ("Ler em voz alta")

1. Abra o arquivo `Vol. 01 (Cap. 001-100).html` no **Microsoft Edge**.
2. Se quiser ir direto a um capítulo, abra o **Índice** no topo (ou clique em *"Continuar de onde parei"* se já começou antes).
3. Clique com o **botão direito** no capítulo onde quer começar → **"Ler em voz alta"** (`Ctrl+Shift+U`) — ou clique no ícone de **Leitura Avançada** (`F9`).
4. Clique em **"Opções de voz"** na barra superior do Edge para escolher uma voz neural em português (ex.: **Microsoft Antonio Online**, **Francisca** ou **Thalita**) e ajustar a velocidade.

### 3. Gerar o EPUB (preservando suas edições no HTML)

Depois de revisar/editar os arquivos HTML se quiser, gere os volumes `.epub` rodando:

```powershell
.\gerar_epub.bat
```

Você também pode passar um HTML específico ou já gerar HTML + EPUB de uma vez:

```powershell
.\gerar_epub.bat "output\Minha Novel\Leitor\Vol. 01 (Cap. 001-100).html"
.\baixar.bat https://site.com/novel/exemplo --epub
```

### Reexportar HTML do cache ou de um EPUB

```powershell
.\leitor.bat
.\leitor.bat "output\Minha Novel\Minha Novel - Vol. 01 (Cap. 001-100).epub"
```

## Procurar atualizações das novels

Para checar se saíram capítulos novos em todas as novels que você já baixou (usando os links salvos no `.cache/` — e buscando automaticamente pelo nome nos sites suportados se não houver link ou se o link salvo ficar fora do ar):

```powershell
.\atualizar.bat
```

Ele mostra uma tabela com quantos capítulos você tem, quantos há no site e pergunta quais você quer atualizar (reaproveitando o cache antigo para baixar apenas os capítulos novos e regenerar só o volume atualizado).

Opções úteis do `atualizar.bat`:
- `.\atualizar.bat --baixar` — baixa todos os capítulos novos automaticamente sem perguntar
- `.\atualizar.bat --apenas-checar` — só mostra a tabela de novidades e sai
- `.\atualizar.bat --buscar "Nome da Novel"` — procura uma novel pelo nome nos sites suportados e mostra quantos capítulos cada site tem
- `.\atualizar.bat --epub` — gera também o EPUB ao atualizar

## Audiobook em MP3 (opcional)

```powershell
.\audiobook.bat
.\audiobook.bat --voz francisca --velocidade +15%
.\audiobook.bat --listar-vozes
```

## Tradução: Google (grátis) ou Gemini (qualidade literária)

Por padrão, novels em inglês são traduzidas com o **Google Tradutor** (grátis). Para usar a **API do Gemini**:

```powershell
$env:GEMINI_API_KEY="SUA_CHAVE_AQUI"
.\baixar.bat https://www.royalroad.com/fiction/12345/exemplo --tradutor gemini
```

Ou manter no idioma original:

```powershell
.\baixar.bat https://www.royalroad.com/fiction/12345/exemplo --sem-traduzir
```

## Sites suportados

- **Novel Phoenix** (`novelphoenix.com`)
- **RoyalRoad** (`royalroad.com`)
- **ScribbleHub** (`scribblehub.com`)
- **NovelMania** (`novelmania.com.br`)
- **Família NovelBin / NovelFull / ReadNovelFull / FreeWebNovel**
- **Família LightNovelWorld / LightNovelPub / LightNovelCave**
- **Sites WordPress com tema Madara** (Central Novel, Vulcan, Kiniga, etc.)
- **Adaptador genérico inteligente**: identifica lista de capítulos e texto automaticamente em outros sites HTML.

## Opções úteis (`baixar.bat`)

| Opção | Descrição | Padrão |
|---|---|---|
| `-v`, `--por-volume` | Capítulos por volume HTML / EPUB / pasta de áudio | `100` |
| `-i`, `--inicio` | Capítulo inicial | `1` |
| `-f`, `--fim` | Capítulo final | último |
| `-d`, `--delay` | Pausa base em segundos entre requisições (scraping e tradutor), com backoff adaptativo automático em 429/403 (até 30s, respeitando `Retry-After`) e recuperação rápida após sucessos | `0.5` |
| `-p`, `--paralelo` | Capítulos baixados/traduzidos em paralelo (padrão `4`; use `--paralelo 1` se quiser sequencial) | `4` |
| `-o`, `--saida` | Pasta de saída | `output` |
| `--epub` | Gera também os arquivos EPUB junto com o HTML | desligado |
| `--apenas-epub` | Gera apenas os EPUBs (sem HTML) | desligado |
| `--sem-html` | Desativa a geração do HTML | desligado |
| `--audio` | Gera também o audiobook em MP3 | desligado |
| `--apenas-audio` | Gera apenas os MP3s (sem HTML/EPUB) | desligado |
| `--voz` | Voz Microsoft (`antonio`, `francisca`, `thalita`...) | `antonio` |
| `--velocidade` | Velocidade da voz (`+15%`, `-10%`, `1.2x`) | `+0%` |
| `--sem-traduzir` | Mantém o idioma original | desligado |
| `--tradutor` | Motor de tradução: `google` ou `gemini` | `google` |
| `--apenas-listar` | Mostra dados e total de capítulos sem baixar | desligado |
| `--forcar` | Ignora cache/MP3 existentes e refaz tudo | desligado |

## Onde ficam os arquivos

```
output/<Nome da Novel>/
├── Leitor/
│   ├── Vol. 01 (Cap. 001-100).html
│   └── Vol. 02 (Cap. 101-200).html
├── <Nome da Novel> - Vol. 01 (Cap. 001-100).epub
├── <Nome da Novel> - Vol. 02 (Cap. 101-200).epub
└── Audiobook/
    └── Vol. 01 (Cap. 001-100)/
        ├── 001 - Capítulo 1.mp3
        └── ...
```
