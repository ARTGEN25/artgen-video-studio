# Estilo Toon Explainer

`style_id`: `toon-explainer` · schema v2 · fonte: `preset:toon-explainer`

## Cores

Paleta travada de 10 cores (mesmas chaves de `palette.hpp`):

| Chave | Cor | Uso |
| --- | --- | --- |
| `bg_top` | `#7EC8E3` | fundo (topo do gradiente) |
| `bg_bottom` | `#F7D9A8` | fundo (base do gradiente) |
| `midground` | `#5DA9A6` | cenário intermediário |
| `ground` | `#3F6B57` | chão / piso |
| `primary` | `#F26B4E` | cor primária de personagens e objetos |
| `secondary` | `#2E4057` | cor secundária / roupas |
| `accent` | `#FFD166` | destaque, energia e chamadas |
| `skin` | `#F2B48C` | pele dos personagens |
| `outline` | `#1B1B24` | contorno e texto principal |
| `shadow` | `#24313F` | sombra de chão e profundidade |

## Traço

- Contorno externo: **6 px** (`outer_stroke_px`)
- Traço interno: **2 px** (`inner_stroke_px`)
- Proporção externo/interno: **3×** (`ratio`)

## Luz

- Ângulo da luz: **49°** (`light_angle_deg`)
- Tons de toon shading: **3** (`toon_tones`)
- Sombra de chão: **ativa** (`floor_shadow`)

## Câmera

- Pan: **1.2%/s** (`pan_pct_sec`)
- Zoom: **3.5%/s** (`zoom_pct_sec`)

## Cortes

- Corte do gancho: **1.2 s** (`hook_cut_sec`)
- Corte mediano: **2.4 s** (`median_cut_sec`)
- Cortes detectados: **0**

## Tipografia e ritmo

- Fonte: `DejaVu Sans` · caixa: `uppercase` · máx. 28 caracteres/linha
- Cena alvo: 4 s · ritmo: 2.6 palavras/s
