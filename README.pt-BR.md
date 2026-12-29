# smag-rex

[🇬🇧 English](README.md) · 🇧🇷 Português

`smag-rex` é um port em Python dos módulos de governança e execução do SMAG. Ele consolida o `oigorbrito/smag`
(Node/TypeScript) e o `oigorbrito/smag-rex` (Python) em uma única base de código, conforme decidido no ADR-0001. Os
repositórios originais são a referência e ainda não foram arquivados.

> Repositório: `oigorbrito/smag-rex`. Os repositórios doadores são referências: `oigorbrito/old-rex` (antigo
> `smag-rex`) e `oigorbrito/old-smag` (antigo `smag`). O nome do pacote Python `smagx` ainda depende de uma decisão separada.

**STATUS: NOT_RELEASED.** Nenhum release foi feito. Ainda não há arquivo de licença versionado (veja
`LICENSE-SELECT.pt-BR.md`; OSPS-LE-03.01 é uma GAP e uma decisão do mantenedor).

## O que foi portado e como é verificado

Cada módulo portado tem um fixture de paridade gerado a partir do original em Node e um teste de replay em Python. Cada
linha do fixture compara o port com o resultado do original, ou com uma divergência declarada (`docs/adr/`). A lista de
módulos, o escopo e as divergências estão em `docs/ARCHITECTURE.md`; as decisões estão em `docs/adr/`.

Testes de paridade passando mostram que o port coincide com os cenários registrados. Eles não mostram que uma execução
real de executor funciona. As execuções reais (Codex, OpenCode, OpenHands, mini-swe-agent, SWE-agent), a execução no
Windows e o intake de missões do GitHub não são verificados aqui. Veja `docs/audits/migration-gate-status.md`.

## Verificação

Python 3.13, somente biblioteca padrão (sem etapa de instalação).

```bash
make verify
```

Isso roda `python scripts/harness.py` (verificações do repositório) e `python -m unittest discover -s tests -v`. O
original em Node só é necessário para regenerar fixtures; veja `tests/fixtures/README.md`.

## Estrutura do repositório

- `src/smagx/` — os módulos portados (o nome do pacote Python depende da mesma decisão de renomeação).
- `tests/` — replays de paridade e testes do harness; `tests/fixtures/` — fixtures registrados e seus geradores.
- `docs/` — arquitetura, testes, maturidade, ADRs, auditorias.
- `policy/project-state.json` — fatos observáveis do projeto usados pelo harness.

## Relato de defeitos

Use as Issues do GitHub para defeitos não sensíveis. Vulnerabilidades de segurança devem seguir `SECURITY.pt-BR.md`.

## Semântica de maturidade

`product_stage` em `policy/project-state.json` é apenas informativo. A meta normativa é `osps_target_level`; veja
`docs/MATURITY.md`.
