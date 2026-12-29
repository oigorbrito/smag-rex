# Como contribuir com o smag-rex

[🇬🇧 English](CONTRIBUTING.md) · 🇧🇷 Português

## Processo de contribuição

1. Abra ou referencie uma issue quando a mudança não for trivial.
2. Trabalhe em uma branch, em vez de commitar direto na branch principal.
3. Mantenha as mudanças com escopo definido e fáceis de revisar.
4. Adicione ou atualize testes quando o comportamento mudar.
5. Rode a verificação canônica localmente (além da suíte de testes da sua stack):

```bash
python scripts/harness.py
python -m unittest discover -s tests -v
```

6. Abra um pull request descrevendo a mudança e a evidência executada.
7. Não relate uma verificação como aprovada a menos que ela tenha sido executada contra a mudança atual.

## Contribuições aceitas

As mudanças devem preservar as interfaces e invariantes documentados, não versionar binários gerados e manter as
mudanças de dependências explícitas e revisáveis.

## Política de testes

Na inicialização do repositório, os testes podem ser mínimos. À medida que o projeto amadurece, o nível-alvo OSPS
aplicável determina se testes automatizados em CI, a documentação da execução dos testes e uma política de atualização de
testes passam a ser obrigatórios. Veja `docs/MATURITY.md`.
