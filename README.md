# Photo Video Digital Pi Show (protótipo)

Slideshow de fotos e vídeos para Raspberry Pi a partir de um **link de
álbum compartilhado do Google Photos**, com item randomizado a cada 10
segundos, **sem baixar nem guardar mídia no dispositivo** (foto só em
memória, vídeo por streaming) e HUD com data/hora, previsão do tempo e
informações do item. Desenvolvido para rodar no Raspberry Pi 3 e testado
em um **Raspberry Pi 3 Model B+ com Raspberry Pi OS de 32 bits**, obtido
pela página oficial do [Raspberry Pi Software](https://www.raspberrypi.com/software/).

## Por que link compartilhado, e não a API do Google Photos?

Em **31/03/2025** o Google mudou a Google Photos Library API: ela passou
a acessar apenas conteúdo criado pelo próprio app, e os escopos de
leitura/compartilhamento (`photoslibrary.readonly`, `sharing`) foram
removidos. Na prática, álbuns compartilhados, inclusive os da família,
saíram da API oficial. A Picker API, que substituiu parte disso, exige
seleção manual das fotos e gera links que expiram em 60 minutos, o que
não serve para um porta-retratos ligado sozinho.

Por isso projetos atuais de photo frame no Raspberry Pi (por exemplo
mimir e metixel-photoframe) usam o **link público do álbum
compartilhado** (`https://photos.app.goo.gl/...`). A página do álbum
embute as URLs das imagens (`lh3.googleusercontent.com/pw/...`), e é
delas que este protótipo extrai a lista de fotos, pedindo ao CDN do
Google uma versão no tamanho da tela (`=w1920-h1080`).

## Como funciona

- `shared_album.py` resolve o link curto e extrai os itens da página
  pública (filtrando avatares e deduplicando). A página traz um bloco
  de dados estruturado (`ds:1`) onde cada item tem URL, dimensões e,
  no caso de vídeo, um metadado interno com a duração; é assim que
  foto e vídeo são distinguidos. Se esse bloco mudar de formato, o
  parser cai para a varredura simples de URLs e tudo vira foto. O
  álbum é relido a cada 30 minutos para pegar itens novos.
- **Vídeos sem baixar**: o mesmo endereço `lh3.../pw/...` do pôster
  serve o vídeo trocando o sufixo: `=m18` (~360p) e `=m22` (~720p)
  são MP4 com suporte a HTTP range, ou seja, streaming progressivo de
  verdade; `=dv` é a versão de download em qualidade cheia, sem
  range, e demora mais para começar. O padrão é `=m22`. A reprodução
  é feita por um processo externo, **mpv** (preferido) ou **ffplay**,
  apontando direto para a URL, em tela cheia, com cache só em RAM
  limitado (`--demuxer-max-bytes`), sem gravar o vídeo em disco. Em
  mpv, o mesmo HUD gráfico do pygame é enviado como uma camada
  transparente sobre o vídeo; a imagem temporária dessa camada fica em
  memória compartilhada. Quando disponível, o mpv renderiza dentro da
  janela do pygame para manter vídeo e fotos na mesma tela. Em saídas
  Wayland que não aceitam essa camada bitmap, o programa exibe um HUD
  textual pelo OSD do mpv.
  Vídeo mais longo que o teto
  (`--video-max-seconds`, padrão 60) é cortado nesse ponto. Se
  mpv/ffplay não estiver instalado, os vídeos são pulados com um
  aviso e o slideshow segue só com fotos. Em `--videos-only` com mpv,
  os vídeos são tocados numa única playlist do player, que permanece
  aberto durante as trocas; vídeos novos detectados na atualização do
  álbum são adicionados à playlist, e o mpv pré-carrega o próximo item
  para reduzir a pausa entre vídeos, mantendo o último quadro visível
  enquanto o próximo vídeo carrega. Com ffplay, a troca continua
  sequencial.
- `src/image_slideshow/slideshow_pi.py` exibe em tela cheia com pygame,
  em ordem aleatória
  sem repetir até esgotar todas as fotos (shuffle bag), trocando a cada
  10 segundos (configurável). A próxima foto é pré-carregada em memória
  (`BytesIO`), nada é gravado em disco. Se a rede falhar, a foto atual
  continua na tela.
- Fotos em tela cheia, crossfade suave de ~800 ms entre imagens e, para
  fotos verticais, fundo desfocado da própria foto preenchendo a tela
  (blur fill) em vez de barras pretas.
- HUD original: relógio e data no alto à esquerda; na faixa inferior,
  temperatura, vento e nascer do sol junto da previsão de cinco dias.
  Os símbolos do tempo usam a fonte de emoji do sistema quando
  disponível. A tipografia escala pelo menor lado da tela para manter a
  legibilidade em orientações horizontal e vertical. Temperatura e previsão via
  [Open-Meteo](https://open-meteo.com) (grátis, sem chave, cache de 30
  minutos; padrão London, lat/lon e cidade configuráveis).

## Como rodar no Raspberry Pi

### Instalação e inicialização automática

1. Em outro computador, use o [Raspberry Pi Imager](https://www.raspberrypi.com/software/)
   para gravar o **Raspberry Pi OS de 32 bits com ambiente Desktop** no
   cartão SD do Raspberry Pi 3 Model B+. Nas configurações do Imager,
   configure a rede e habilite o SSH (além de definir usuário e senha).
   Insira o cartão no Pi e ligue-o.

2. No computador, conecte-se ao Raspberry Pi por SSH:

   ```bash
   ssh <usuario>@<ip-do-raspberry>
   ```

3. No terminal SSH, instale o [uv](https://docs.astral.sh/uv/) e clone
   o repositório:

   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   source ~/.local/bin/env
   git clone https://github.com/EngDiego/photo-video-digital-pi-show.git
   cd photo-video-digital-pi-show
   ```

4. Configure o álbum no `config.yaml`:

   ```bash
   nano config.yaml
   ```

   Troque `https://photos.app.goo.gl/SEU_ALBUM` pelo link compartilhado
   do seu álbum. Se quiser, ajuste também a cidade, latitude e longitude.
   Salve com `Ctrl+O`, pressione Enter e saia com `Ctrl+X`.

5. No Raspberry Pi OS de 32 bits, instale as bibliotecas necessárias
   para compilar o pygame (não há wheel pré-compilada para esta
   arquitetura):

   ```bash
   sudo apt install build-essential python3-dev pkg-config libsdl2-dev libsdl2-image-dev libsdl2-mixer-dev libsdl2-ttf-dev libfreetype6-dev libportmidi-dev
   ```

   Em seguida, execute o script para instalar as dependências Python e
   configurar a inicialização automática:

   ```bash
   chmod +x setup_autostart.sh
   ./setup_autostart.sh
   ```

   O script sincroniza as dependências com o `uv` (usando Python
   3.11–3.13 quando disponível) e configura o programa para abrir em
   tela cheia ao iniciar a sessão gráfica. Em Raspberry Pi OS de 32
   bits, ele avisa se as bibliotecas de desenvolvimento acima estiverem
   faltando. Reinicie o Raspberry Pi; depois disso, o slideshow inicia
   automaticamente quando o sistema ligar. Para reprodução de vídeos,
   instale também `mpv` com `sudo apt install mpv`.

   Os logs da inicialização ficam em
   `~/.local/state/image-slideshow/autostart.log`. Para desativar a
   inicialização automática, execute `./setup_autostart.sh --remove`.

### Execução manual

Com [uv](https://docs.astral.sh/uv/), que cria o ambiente e instala as
dependências sozinho na primeira vez, execute em um terminal da sessão
gráfica do Raspberry Pi:

```bash
cd photo-video-digital-pi-show
uv run python3 main.py --fullscreen
```

Para iniciar pelo SSH e exibir no monitor do Pi, o desktop precisa estar
aberto e o comando deve usar a mesma conta da sessão gráfica. Este
comando foi confirmado no Raspberry Pi OS com Wayland (labwc):

```bash
cd ~/photo-video-digital-pi-show
XDG_RUNTIME_DIR="/run/user/$(id -u)" WAYLAND_DISPLAY=wayland-0 \
  uv run python3 main.py --fullscreen
```

Se a sessão gráfica usar X11, use:

```bash
cd ~/photo-video-digital-pi-show
DISPLAY=:0 XAUTHORITY="$HOME/.Xauthority" \
  uv run python3 main.py --fullscreen
```

Para interromper, pressione `Ctrl+C` no terminal SSH. Se a janela não
abrir, confirme que o desktop está iniciado no Pi e identifique o tipo
da sessão com `loginctl list-sessions` e
`loginctl show-session ID -p Type -p State -p Name` (substitua `ID` pelo
identificador da sessão gráfica). O processo iniciado pelo SSH permanece
vinculado ao terminal; use `tmux` ou a inicialização automática para
mantê-lo ativo após desconectar.

O arquivo aceita vários links em `albums`; seus itens entram na mesma
rotação aleatória. As opções ficam em `settings`:

```bash
albums:
  - https://photos.app.goo.gl/SEU_ALBUM
settings:
  image_interval_seconds: 10
  lat: 51.5072
  lon: -0.1276
  city: London
  refresh_minutes: 30
  windowed: false
  mode: all                 # all, videos ou photos
  orientation: both         # both, landscape ou portrait
  video_max_seconds: 60
  video_quality: m22        # m18, m22 ou dv
  video_muted: false        # true = sem som; false = com som
  portrait_video_zoom: 0.35 # 0 mantém o vídeo inteiro; aumenta para ampliar

hud:
  footer_opacity: 45        # 0 transparente; 255 opaco
  footer_top_ratio: 0.75
  margin_ratio: 0.025
  font_scale: 1.0
  forecast_font_scale: 1.3
  forecast_text_row_gap_ratio: 0.10
  font_family: ubuntu     # ubuntu, noto-sans, noto-sans-display, dejavu-sans
  forecast_days: 5
  show_seconds: true
  show_wind: true
  show_sunrise: true
  show_current_temperature: true
  show_credits: true
  credits_name: Photo Video Digital Pi Show
```

`image_interval_seconds` define quantos segundos cada imagem fica visível;
`video_max_seconds` define o limite máximo de reprodução de cada vídeo.
`orientation` filtra fotos e vídeos pela orientação: `landscape` inclui
itens mais largos que altos, `portrait` inclui os mais altos que largos,
e `both` mantém todas as orientações (incluindo imagens quadradas).
Itens sem dimensões conhecidas são mantidos e sinalizados no terminal
para evitar descartá-los sem aviso.
`portrait_video_zoom` ajusta somente vídeos verticais: `0` mostra o quadro
inteiro, valores positivos ampliam a imagem e cortam mais as bordas
(faixa permitida de `0` a `2`). A orientação é aplicada individualmente
em cada vídeo da playlist quando reproduzido com mpv.
As opções em `hud` personalizam transparência e disposição/tamanho dos
elementos visuais. `footer_opacity` aceita valores de 0 (transparente) a
255 (opaco); `forecast_days` aceita de 1 a 7. As opções `show_*` ligam ou
desligam elementos individuais. `font_family` escolhe uma fonte moderna e
legível disponível no sistema, com fallback automático para outras fontes
instaladas. `forecast_font_scale` aumenta ou reduz apenas as fontes da
previsão (padrão 1.3). `forecast_text_row_gap_ratio` controla o espaço
vertical entre a probabilidade de chuva e as temperaturas mínima/máxima
(padrão 0.10; valores permitidos de 0.08 a 0.18). Os créditos ficam pequenos no canto inferior direito;
o ano do copyright é atualizado automaticamente.

Para usar outro arquivo de configuração, passe `--config caminho.yaml`.
Opções informadas na linha de comando sobrescrevem o YAML. Por exemplo,
`--album-url URL` troca a lista configurada (pode ser repetido para
substituir por vários links), `--windowed`/`--fullscreen` escolhe a janela,
e `--videos-only`, `--no-videos` ou `--all-media` escolhe o conteúdo.
Sair: `Esc` ou `q` (durante um vídeo, `q`/`Esc` fecha o player e volta
ao slideshow).

### Vídeos

Pré-requisito no Pi (binário do sistema, não é dependência Python):

```bash
sudo apt install mpv
```

Modos de rotação:

```bash
# usar os álbuns/opções definidos em config.yaml
uv run python3 main.py

# só vídeos, um atrás do outro em ordem aleatória (bom para testar)
uv run python3 main.py --videos-only

# só fotos, ignorando os vídeos do álbum
uv run python3 main.py --no-videos
```

`image_interval_seconds` controla o tempo de cada imagem; `video_max_seconds`
limita a duração de cada vídeo. `settings.mode` define `all`, `videos` ou
`photos` como padrão; as opções
de modo da linha de comando prevalecem. `--videos-only` também pode vir da variável de ambiente
`IMAGE_SLIDESHOW_VIDEOS_ONLY=1` (e `--no-videos` de
`IMAGE_SLIDESHOW_NO_VIDEOS=1`). Se o álbum não tiver vídeo detectável,
o modo só vídeos avisa e encerra sem travar.

`settings.video_muted` define se os vídeos tocam sem som (`true`) ou com
som (`false`). Também pode ser sobrescrito na linha de comando com
`--video-muted` ou `--video-audio`. Outras opções de vídeo:
`--video-max-seconds 60` (teto por vídeo),
`--video-quality m18|m22|dv` (padrão `m22`, ~720p streaming; `m18`
para rede fraca; `dv` qualidade cheia, começo mais lento).

## Testes

```bash
uv run python -m unittest discover -v
```

Os testes ficam em `test/` e usam HTML sintético, sem rede. Na validação
real contra um álbum de gatinhos
compartilhado por link, a extração retornou o título do álbum, 288
fotos e 12 vídeos com duração (8s a 191s); sondas só de cabeçalho
confirmaram `=m18`/`=m22` como MP4 com HTTP range (206) e `=dv` como
MP4 de download sem range.

## Limitações honestas

- A página pública do álbum **não é uma API oficial**: o formato pode
  mudar sem aviso e a extração pode parar de funcionar até o parser ser
  ajustado. Use apenas álbuns compartilhados por link de propósito.
- **Metadados da foto não vêm na página**: não há EXIF, data da foto nem
  descrição por imagem. O HUD mostra o que existe de verdade: título do
  álbum, posição na lista, resolução exibida, relógio e tempo.
- A lista extraída é a que a página pública entrega de uma vez; álbuns
  muito grandes podem não expor todas as fotos sem rolagem, então a
  contagem pode ser menor que o total real do álbum.
- Cada foto é buscada da rede na hora de exibir (streaming em memória).
  Sem internet, o slideshow mantém a última foto e tenta de novo.
- Vídeo depende do player do sistema (mpv/ffplay) e da rede durante
  toda a reprodução: é streaming, não há cópia local para tocar
  offline. As URLs `=m18`/`=m22`/`=dv` e o metadado que marca um item
  como vídeo são comportamento observado da página pública, não API
  oficial; podem mudar ou expirar, e nesse caso o vídeo é pulado e o
  slideshow segue. A qualidade padrão (`=m22`, ~720p) é uma versão
  transcodificada pelo Google, não o arquivo original da câmera.


## Execução local

```bash
uv run --python 3.13 python main.py
```