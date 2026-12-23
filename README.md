# Webnovel Scraper → EPUB, Leitor HTML & Audiobook (Volumes de 100 + Tradução PT-BR)

Ferramenta simples de terminal para baixar webnovels a partir do link da página principal, **traduzir automaticamente para PT-BR quando estiver em inglês**, gerar livros **EPUB** em **volumes de 100 capítulos**, exportar um **Leitor HTML local** para ouvir na hora com a narração nativa do Microsoft Edge e, opcionalmente, gerar **Audiobooks em MP3** com Edge-TTS.

## Instalação (primeira vez)

1. Instale o **Python 3.10+** (se ainda não tiver): baixe em https://www.python.org/downloads/ e **marque a opção "Add python.exe to PATH"** na tela inicial do instalador.
2. Na pasta do projeto, dê dois cliques em `instalar.bat` ou rode no PowerShell:

```powershell
.\instalar.bat
```

O instalador cria o ambiente virtual `.venv` automaticamente e instala todas as dependências de `requirements.txt`. Depois disso você só precisa usar `.\baixar.bat`, `.\leitor.bat` e `.\audiobook.bat`.

## Como usar (EPUB)

No PowerShell (dentro desta pasta):

```powershell
.\baixar.bat https://site-da-novel.com/novel/nome-da-novel
```

Ou sem passar o link (ele pede no terminal):

```powershell
.\baixar.bat
```

- Se a novel estiver em **português**, baixa direto sem traduzir.
- Se a novel estiver em **inglês**, traduz automaticamente para **PT-BR** usando Google Tradutor (grátis, sem chave de API).

## Leitor HTML local (Narração instantânea no Microsoft Edge)

Em vez de esperar gerar arquivos MP3 capítulo por capítulo, você pode exportar os volumes traduzidos como **arquivos HTML locais** (1 arquivo a cada 100 capítulos) e usar a narração neural nativa do **Microsoft Edge** na hora, sem esperar conversão de áudio.

### Como gerar (reaproveitando o cache ou um EPUB)

- **A partir de uma novel já baixada em `.cache/`** (instantâneo, sem baixar nem traduzir nada de novo):
  ```powershell
  .\leitor.bat
  ```
- **A partir de um `.epub` já gerado:**
  ```powershell
  .\leitor.bat "output\Minha Novel\Minha Novel - Vol. 01 (Cap. 001-100).epub"
  ```
- **Já gerar junto com o EPUB ao baixar um link:**
  ```powershell
  .\baixar.bat https://site.com/novel/exemplo --html
  ```
  *(Ou `--apenas-html` se quiser exportar somente o HTML sem gerar EPUB.)*

### Onde ficam os arquivos HTML

```
output/<Nome da Novel>/Leitor/
├── Vol. 01 (Cap. 001-100).html
├── Vol. 02 (Cap. 101-200).html
└── ...
```

### Como ouvir no Microsoft Edge

1. Abra o arquivo `Vol. 01 (Cap. 001-100).html` no **Microsoft Edge** (pode dar dois cliques ou arrastar o arquivo para o navegador).
2. Se quiser pular para um capítulo específico, abra o **Índice** no topo (ou clique em *"Continuar de onde parei"* se já começou a ler antes).
3. Clique com o **botão direito** no parágrafo ou título do capítulo onde quer começar e escolha **"Ler em voz alta"** (atalho: `Ctrl+Shift+U`) — ou clique no ícone da **Leitura Avançada** na barra de endereços (`F9`).
4. Na barra superior da narração do Edge, clique em **"Opções de voz"** para escolher uma voz neural em português (ex.: **Microsoft Antonio Online**, **Francisca** ou **Thalita**) e ajustar a **velocidade**.

## Como gerar Audiobook em MP3 (opcional)

### 1. A partir de uma novel que você já baixou

```powershell
.\audiobook.bat
```

Ele detecta automaticamente as novels já baixadas no `.cache/` e gera **1 MP3 por capítulo** organizados em pastas de 100 capítulos (com capa, autor, álbum e número da faixa nos metadados ID3).

Para testar só nos 3 primeiros capítulos primeiro:

```powershell
.\audiobook.bat --fim 3
```

### 2. A partir de um arquivo `.epub` existente

```powershell
.\audiobook.bat "output\Minha Novel\Minha Novel - Vol. 01 (Cap. 001-100).epub"
```

### 3. Baixar + traduzir + gerar EPUB e Audiobook de uma vez

```powershell
.\baixar.bat https://site.com/novel/exemplo --audio
```

### Trocar voz e velocidade

A voz padrão é masculina PT-BR (**Antonio** — `pt-BR-AntonioNeural`). Você pode trocar facilmente:

```powershell
.\audiobook.bat --voz francisca --velocidade +15%
.\audiobook.bat --voz thalita --velocidade 1.2x
.\audiobook.bat --listar-vozes
```

Atalhos de voz: `antonio` (`pt-BR-AntonioNeural`), `francisca` (`pt-BR-FranciscaNeural`), `thalita` (`pt-BR-ThalitaMultilingualNeural`), `andrew`, `ava`, `brian`.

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
| `-v`, `--por-volume` | Capítulos por volume EPUB / HTML / pasta de áudio | `100` |
| `-i`, `--inicio` | Capítulo inicial | `1` |
| `-f`, `--fim` | Capítulo final | último |
| `-d`, `--delay` | Pausa em segundos entre requisições | `0.5` |
| `-o`, `--saida` | Pasta de saída | `output` |
| `--html` | Exporta também o leitor HTML local por volume | desligado |
| `--apenas-html` | Exporta apenas o leitor HTML local (sem EPUB) | desligado |
| `--audio` | Gera também o audiobook em MP3 | desligado |
| `--apenas-audio` | Gera apenas os MP3s (sem EPUB) | desligado |
| `--voz` | Voz Microsoft (`antonio`, `francisca`, `thalita`...) | `antonio` |
| `--velocidade` | Velocidade da voz (`+15%`, `-10%`, `1.2x`) | `+0%` |
| `--sem-traduzir` | Mantém o idioma original | desligado |
| `--tradutor` | Motor de tradução: `google` ou `gemini` | `google` |
| `--apenas-listar` | Mostra dados e total de capítulos sem baixar | desligado |
| `--forcar` | Ignora cache/MP3 existentes e refaz tudo | desligado |

## Onde ficam os arquivos

```
output/<Nome da Novel>/
├── <Nome da Novel> - Vol. 01 (Cap. 001-100).epub
├── <Nome da Novel> - Vol. 02 (Cap. 101-200).epub
├── Leitor/
│   ├── Vol. 01 (Cap. 001-100).html
│   └── Vol. 02 (Cap. 101-200).html
└── Audiobook/
    ├── Vol. 01 (Cap. 001-100)/
    │   ├── 001 - Capítulo 1.mp3
    │   ├── 002 - Capítulo 2.mp3
    │   └── ...
    └── Vol. 02 (Cap. 101-200)/
        └── ...
```
