# PI1 Toolkit — geração de PDFs

O `toolkit_proj_integrador.py` gera PDFs dos documentos Markdown do repositório do Projeto Integrador 1.

## Requisitos

- Python 3.9 ou superior.
- [Pandoc](https://pandoc.org/installing.html) instalado e disponível no `PATH`.
- Bibliotecas Python listadas em `requirements.txt`.
- Repositório Git clonado localmente, com nome no padrão `2026.2_PI1_Grupo1_Diogo` ou `2026_2_PI1_Grupo02_Bruno`.
- Remoto Git `origin` configurado. Ele é usado para inserir, no final de cada PDF, o link para o commit atual.

No Ubuntu/WSL, instale o Pandoc com:

```bash
sudo apt update
sudo apt install pandoc
```

Instale as bibliotecas Python na raiz do repositório:

```bash
python -m pip install -r requirements.txt
```

## Uso

Execute os comandos a partir de qualquer pasta dentro do repositório:

```bash
# Listar os documentos disponíveis
python toolkit_proj_integrador.py list

# Gerar um PDF específico (exemplo: EAP)
python toolkit_proj_integrador.py pdf 3

# Gerar vários PDFs
python toolkit_proj_integrador.py pdf 1 4.1 7.5

# Gerar todos os PDFs
python toolkit_proj_integrador.py pdf all

# Exibir professor, grupo e informações do repositório
python toolkit_proj_integrador.py info

# Remover os PDFs gerados para a equipe
python toolkit_proj_integrador.py clean
```

Os identificadores disponíveis são `1`, `2`, `3`, `4.1`, `4.2`, `4.3`, `4.4`, `5`, `6`, `7.1`, `7.2`, `7.3`, `7.4`, `7.5`, `8` e `9`.

## Geração do PDF da EAP

O comando abaixo executa todo o processo da Estrutura Analítica do Produto:

```bash
python toolkit_proj_integrador.py pdf 3
```

O Toolkit lê `docs/eap.csv` (arquivo tabulado, separado por TAB), gera `docs/figs/diagrama_eap.png`, atualiza a referência da figura em `docs/3 - EAP.md` e compila o PDF. Portanto, o arquivo `eap.csv` deve estar em `docs/`.

## Saída

Por padrão, os PDFs são salvos em `docs/build/`. A orientação é retrato, exceto para o cronograma (`5`) e os documentos de testes (`7.1` a `7.5`), que são gerados em paisagem.

Linhas Markdown que começam exatamente com `> ` são tratadas como instruções aos alunos: permanecem no arquivo `.md`, mas são omitidas dos PDFs.

Cada PDF recebe, ao final, um link para o commit `HEAD` do repositório. Para que esse link identifique a versão do conteúdo gerado, faça commit das alterações antes de gerar os PDFs.

## Sincronização do cronograma

A sincronização usa o GitHub Projects por meio do [GitHub CLI (`gh`)](https://cli.github.com/):

```bash
gh auth login
gh auth refresh -h github.com -s read:project
python toolkit_proj_integrador.py cronograma
```

O comando `sync` também está disponível como alternativa. A sincronização atualiza a seção automatizada do cronograma em `docs/5 - Cronograma.md`.
