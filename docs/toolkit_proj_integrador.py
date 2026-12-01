#!/usr/bin/env python3
"""
PI1 Toolkit - ferramenta local para os repositórios do Projeto Integrador 1.

Requisitos:
  - Python 3.9+
  - Pandoc instalado e disponível no PATH.
  - Repositório Git com nome no padrão:
      2026.2_PI1_Grupo1_Diogo
      2026_2_PI1_Grupo02_Bruno

Uso:
  python toolkit_proj_integrador.py --help
  python toolkit_proj_integrador.py pdf all
  python toolkit_proj_integrador.py pdf 1 4.1 7.5
  python toolkit_proj_integrador.py clean
  python toolkit_proj_integrador.py info

A sincronização do cronograma usa GitHub Projects via GitHub CLI (gh).
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import html
import hashlib
import mimetypes
import json
import tempfile
import urllib.request
import urllib.parse
import urllib.error
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional


# ---------------------------------------------------------------------------
# Configuração dos documentos: receitas e nomes preservados do Makefile.
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Document:
    identifier: str
    source: str
    suffix: str
    landscape: bool = False


DOCUMENTS = [
    Document("1", "1 - TAP.md", "01_TAP"),
    Document("2", "2 - Requisitos.md", "02_Requisitos", True),
    Document("3", "3 - EAP.md", "03_EAP"),
    Document("4.1", "4.1 - Projeto conceitual de estruturas.md", "04_Estruturas"),
    Document("4.2", "4.2 - Projeto conceitual de energia.md", "04_Energia"),
    Document("4.3", "4.3 - Projeto conceitual de hardware.md", "04_Hardware"),
    Document("4.4", "4.4 - Projeto conceitual de software.md", "04_Software"),
    Document("5", "5 - Cronograma.md", "05_Cronograma", True),
    Document("6", "6 - Orçamento.md", "06_Orcamento"),
    Document("7.1", "7.1 - Testes de estrutura.md", "07_Estruturas", True),
    Document("7.2", "7.2 - Testes de energia.md", "07_Energia", True),
    Document("7.3", "7.3 - Testes de hardware.md", "07_Hardware", True),
    Document("7.4", "7.4 - Testes de software.md", "07_Software", True),
    Document("7.5", "7.5 - Testes de integração.md", "07_Integracao", True),
    Document("8", "8 - Avaliação de desempenho.md", "08_Avaliacao_desempenho", True),
    Document("9", "9 - Relatório de encerramento do projeto.md", "09_Encerramento"),
]

PANDOC_BASE_ARGS = [
    "-V", "geometry:margin=0.8in",
    "-V", "geometry:a4paper",
]


# ---------------------------------------------------------------------------
# Identificação automática da equipe pelo nome do repositório.
# ---------------------------------------------------------------------------

REPOSITORY_PATTERN = re.compile(
    r"^(?P<year>20\d{2})[._](?P<semester>[12])_PI1_"
    r"Grupo(?P<group>\d+)_(?P<professor>.+)$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RepositoryInfo:
    repository_name: str
    year: int
    semester: int
    group: int
    professor: str

    @property
    def prefix(self) -> str:
        return f"Prof_{self.professor}_Grupo_{self.group}"

    @property
    def course_term(self) -> str:
        return f"{self.year}.{self.semester}"


def find_repository_root(start: Optional[Path] = None) -> Path:
    """Localiza a raiz Git, subindo a partir do diretório atual."""
    current = (start or Path.cwd()).resolve()
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    raise RuntimeError(
        "Não foi possível localizar a raiz do repositório Git. "
        "Execute o PI1 Toolkit dentro de um clone do repositório da equipe."
    )


def get_repository_name(root: Path) -> str:
    """Obtém o nome do repositório pelo diretório raiz."""
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, check=True,
    )
    return Path(result.stdout.strip()).name


def parse_repository_info(repository_name: str) -> RepositoryInfo:
    match = REPOSITORY_PATTERN.match(repository_name)
    if not match:
        raise ValueError(
            f"Nome de repositório não reconhecido: {repository_name!r}.\n"
            "Padrões aceitos: 2026.2_PI1_Grupo1_Diogo ou "
            "2026_2_PI1_Grupo02_Bruno."
        )

    return RepositoryInfo(
        repository_name=repository_name,
        year=int(match.group("year")),
        semester=int(match.group("semester")),
        group=int(match.group("group")),
        professor=match.group("professor").strip(),
    )


def load_context() -> tuple[Path, RepositoryInfo, Path]:
    root = find_repository_root()
    repo_name = get_repository_name(root)
    info = parse_repository_info(repo_name)

    # Os arquivos Markdown ficam em docs/. Se o script for executado a partir
    # de dentro de docs/, a raiz Git continua sendo detectada corretamente.
    docs_dir = root / "docs"
    if not docs_dir.is_dir():
        raise RuntimeError(f"A pasta de documentação não foi encontrada: {docs_dir}")

    return root, info, docs_dir




# ---------------------------------------------------------------------------
# Preparação de imagens para o Pandoc.
#
# O Pandoc não converte tags HTML <img> para imagens em PDF (LaTeX).
# Além disso, imagens remotas precisam ser baixadas antes da compilação.
# Esta rotina converte <img> em Markdown e disponibiliza imagens locais
# temporárias, sem alterar os arquivos .md originais.
# ---------------------------------------------------------------------------

HTML_IMAGE_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
HTML_FIGURE_TAG_RE = re.compile(r"</?(?:figure|figcaption)\b[^>]*>", re.IGNORECASE)
MARKDOWN_IMAGE_RE = re.compile(
    r"!\[(?P<alt>[^\]]*)\]\((?P<destination><[^>]+>|[^)\s]+)(?P<title>\s+['\"][^'\"]*['\"])?\)"
)


def _html_attribute(tag: str, attribute: str) -> Optional[str]:
    match = re.search(
        rf"\b{re.escape(attribute)}\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))",
        tag,
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    return next((value for value in match.groups() if value is not None), None)


def convert_html_images(markdown: str) -> str:
    """Converte tags HTML <img> em imagens Markdown compreendidas pelo Pandoc."""

    def replace_image(match: re.Match) -> str:
        tag = match.group(0)
        image_src = _html_attribute(tag, "src")
        if not image_src:
            return ""

        alt = html.unescape(_html_attribute(tag, "alt") or "")
        width = _html_attribute(tag, "width")
        style = _html_attribute(tag, "style") or ""

        attributes = ""
        if width:
            width = width.strip()
            # O template usa width="450" para duas imagens lado a lado.
            # Em PDF, 450px ocupa cerca de 4,7 polegadas por imagem e faz
            # a tabela ultrapassar a largura útil da página. Limitamos essas
            # imagens a 45% da largura do texto para manter as duas colunas.
            if width.isdigit() or re.fullmatch(r"\\d+(?:\\.\\d+)?\\s*px", width, re.I):
                attributes = "{width=45%}"
            else:
                attributes = f"{{width={width}}}"
        else:
            style_width = re.search(
                r"width\\s*:\\s*(\\d+(?:\\.\\d+)?\\s*(?:px|%|cm|mm|in))",
                style,
                flags=re.IGNORECASE,
            )
            if style_width:
                style_value = style_width.group(1).replace(" ", "")
                if style_value.lower().endswith("px"):
                    attributes = "{width=45%}"
                else:
                    attributes = f"{{width={style_value}}}"

        # Destinos com espaços são delimitados por <...>.
        destination = html.unescape(image_src.strip())
        if any(char.isspace() for char in destination):
            destination = f"<{destination}>"

        return f"![{alt}]({destination}){attributes}"

    markdown = HTML_IMAGE_RE.sub(replace_image, markdown)

    # As tags <figure> e <figcaption> são HTML e não são renderizadas
    # pelo writer LaTeX do Pandoc. O conteúdo interno é preservado.
    markdown = HTML_FIGURE_TAG_RE.sub("", markdown)
    return markdown


def _download_or_resolve_image(
    destination: str,
    docs_dir: Path,
    asset_dir: Path,
    downloaded: dict[str, Path],
) -> str:
    """Retorna caminho local absoluto para uma imagem local ou remota."""
    destination = destination.strip()

    # Imagens embutidas em data URI são deixadas para o Pandoc.
    if destination.startswith("data:"):
        return destination

    parsed = urllib.parse.urlparse(destination)
    if parsed.scheme in ("http", "https"):
        cache_key = destination
        if cache_key in downloaded:
            return str(downloaded[cache_key])

        suffix = Path(urllib.parse.unquote(parsed.path)).suffix
        if not suffix:
            suffix = ".img"
        filename = hashlib.sha256(destination.encode("utf-8")).hexdigest()[:16] + suffix
        local_path = asset_dir / filename

        if not local_path.exists():
            request = urllib.request.Request(
                destination,
                headers={"User-Agent": "PI1-Toolkit/1.0"},
            )
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    content = response.read()
                    content_type = response.headers.get_content_type()
                if suffix == ".img":
                    guessed = mimetypes.guess_extension(content_type)
                    if guessed:
                        local_path = asset_dir / (
                            hashlib.sha256(destination.encode("utf-8")).hexdigest()[:16]
                            + guessed
                        )
                local_path.write_bytes(content)
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                raise RuntimeError(
                    "Não foi possível baixar a imagem remota usada na documentação:\n"
                    f"  {destination}\n"
                    "Verifique sua conexão com a internet e se a imagem está pública."
                ) from exc

        downloaded[cache_key] = local_path
        return str(local_path)

    # Caminho local: relativo ao arquivo Markdown dentro de docs/.
    local_source = Path(urllib.parse.unquote(parsed.path))
    if not local_source.is_absolute():
        local_source = (docs_dir / local_source).resolve()

    if not local_source.is_file():
        raise FileNotFoundError(
            "Imagem referenciada no Markdown não encontrada:\n"
            f"  {destination}\n"
            f"Procurado em: {local_source}"
        )

    cache_key = str(local_source)
    if cache_key in downloaded:
        return str(downloaded[cache_key])

    suffix = local_source.suffix or ".img"
    local_copy = asset_dir / (
        hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:16] + suffix
    )
    if not local_copy.exists():
        shutil.copy2(local_source, local_copy)
    downloaded[cache_key] = local_copy
    return str(local_copy)


def prepare_markdown_images(
    source: Path,
    docs_dir: Path,
    asset_dir: Path,
) -> Path:
    """
    Cria uma cópia temporária do Markdown com imagens em caminhos locais.
    O arquivo original nunca é modificado.
    """
    markdown = source.read_text(encoding="utf-8")

    # Linhas iniciadas por "> " são instruções destinadas aos alunos.
    # Elas permanecem no Markdown versionado, mas não aparecem nos PDFs.
    markdown = "".join(
        line for line in markdown.splitlines(keepends=True)
        if not line.startswith("> ")
    )

    markdown = convert_html_images(markdown)
    downloaded: dict[str, Path] = {}

    def replace_markdown_image(match: re.Match) -> str:
        alt = match.group("alt")
        destination = match.group("destination")
        title = match.group("title") or ""

        # Pandoc aceita destinos delimitados por <...>.
        if destination.startswith("<") and destination.endswith(">"):
            destination = destination[1:-1]

        local_destination = _download_or_resolve_image(
            destination, docs_dir, asset_dir, downloaded
        )
        return f"![{alt}](<{local_destination}>){title}"

    markdown = MARKDOWN_IMAGE_RE.sub(replace_markdown_image, markdown)

    prepared = asset_dir / "documento_para_pdf.md"
    prepared.write_text(markdown, encoding="utf-8")
    return prepared


# ---------------------------------------------------------------------------
# Compilação PDF: implementação Python equivalente às receitas do Makefile.
# ---------------------------------------------------------------------------

def check_pandoc() -> str:
    executable = shutil.which("pandoc")
    if not executable:
        raise RuntimeError(
            "Pandoc não foi encontrado no PATH.\n"
            "No Ubuntu/WSL, instale com:\n"
            "  sudo apt update && sudo apt install pandoc"
        )
    return executable


def select_documents(identifiers: Iterable[str]) -> list[Document]:
    requested = list(identifiers)
    if requested == ["all"]:
        return DOCUMENTS

    by_id = {doc.identifier: doc for doc in DOCUMENTS}
    invalid = [item for item in requested if item not in by_id]
    if invalid:
        valid = " ".join(doc.identifier for doc in DOCUMENTS)
        raise ValueError(
            f"Identificador(es) inválido(s): {', '.join(invalid)}.\n"
            f"Identificadores disponíveis: {valid} ou all."
        )

    # Preserva a ordem original do Makefile, sem duplicar documentos.
    selected = set(requested)
    return [doc for doc in DOCUMENTS if doc.identifier in selected]


def get_current_commit_url(root: Path) -> tuple[str, str]:
    """Retorna o hash e a URL web do commit HEAD no remoto origin."""
    commit = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    remote = subprocess.run(
        ["git", "-C", str(root), "remote", "get-url", "origin"],
        capture_output=True, text=True,
    )
    if remote.returncode != 0 or not remote.stdout.strip():
        raise RuntimeError(
            "Não foi possível obter o remoto 'origin'. Configure o remoto GitHub "
            "para incluir o link do commit nos PDFs."
        )

    remote_url = remote.stdout.strip()
    # Converte URLs SSH e HTTPS do GitHub para a forma web.
    ssh_match = re.match(r"git@([^:]+):(.+)$", remote_url)
    if ssh_match:
        host, repository = ssh_match.groups()
        web_base = f"https://{host}/{repository}"
    else:
        parsed = urllib.parse.urlparse(remote_url)
        if parsed.scheme not in ("https", "http") or not parsed.netloc:
            raise RuntimeError(
                f"Formato de remoto não reconhecido para gerar o link do commit: {remote_url}"
            )
        web_base = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"

    web_base = web_base.removesuffix(".git").rstrip("/")
    return commit, f"{web_base}/commit/{commit}"


def compile_document(
    doc: Document,
    docs_dir: Path,
    output_dir: Path,
    info: RepositoryInfo,
    pandoc: str,
) -> Path:
    source = docs_dir / doc.source
    if not source.is_file():
        raise FileNotFoundError(f"Arquivo Markdown não encontrado: {source}")

    root = find_repository_root(docs_dir)
    commit, commit_url = get_current_commit_url(root)
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f"{info.prefix}_{doc.suffix}.pdf"

    # Para o documento 3, atualiza primeiro a figura no próprio Markdown.
    # A imagem fica versionável em docs/figs e é referenciada por caminho relativo.
    if doc.identifier == "3":
        eap_image = generate_eap_image(docs_dir, docs_dir / "figs")
        update_eap_markdown_image(source)

    # Prepara uma cópia temporária do Markdown. Isso corrige tags HTML <img>
    # e resolve imagens locais/remotas para caminhos aceitos pelo Pandoc.
    with tempfile.TemporaryDirectory(prefix="pi1_pdf_") as temporary_directory:
        asset_dir = Path(temporary_directory)
        prepared_source = prepare_markdown_images(source, docs_dir, asset_dir)

        # O link do commit é acrescentado somente à cópia temporária; o Markdown
        # original permanece inalterado. O rodapé aparece ao final do PDF.
        with prepared_source.open("a", encoding="utf-8") as markdown_file:
            markdown_file.write(
                "\n\n---\n\n"
                f"**Versão do repositório:** "
                f"[commit `{commit[:12]}`]({commit_url})\n"
            )

        command = [
            pandoc,
            *PANDOC_BASE_ARGS,
        ]
        if doc.landscape:
            command.extend(["-V", "geometry:landscape"])

        command.extend([str(prepared_source), "-o", str(output)])

        print(f"[PDF] {doc.identifier}: {doc.source}")
        subprocess.run(command, check=True)

    print(f"      -> {output.relative_to(root)}")
    print(f"      Commit: {commit_url}")
    return output


def compile_pdfs(
    identifiers: Iterable[str],
    docs_dir: Path,
    output_dir: Path,
    info: RepositoryInfo,
) -> list[Path]:
    pandoc = check_pandoc()
    documents = select_documents(identifiers)
    generated = []

    for doc in documents:
        generated.append(
            compile_document(doc, docs_dir, output_dir, info, pandoc)
        )

    print(f"\nConcluído: {len(generated)} PDF(s) gerado(s).")
    return generated


def clean_pdfs(output_dir: Path, info: RepositoryInfo) -> int:
    if not output_dir.exists():
        print("Não há diretório de saída para limpar.")
        return 0

    removed = 0
    for pdf in output_dir.glob(f"{info.prefix}_*.pdf"):
        pdf.unlink()
        print(f"Removido: {pdf.name}")
        removed += 1

    print(f"Concluído: {removed} PDF(s) removido(s).")
    return removed




# ---------------------------------------------------------------------------
# Diagnóstico do GitHub Projects (API GraphQL via GitHub CLI).
# ---------------------------------------------------------------------------

PROJECT_INSPECTION_QUERY = r"""
query($owner: String!, $number: Int!) {
  organization(login: $owner) {
    projectV2(number: $number) {
      id
      title
      url
      fields(first: 100) {
        nodes {
          __typename
          ... on ProjectV2FieldCommon {
            name
          }
          ... on ProjectV2SingleSelectField {
            name
            options {
              id
              name
            }
          }
          ... on ProjectV2IterationField {
            name
            configuration {
              iterations {
                id
                title
                startDate
                duration
              }
            }
          }
        }
      }
      items(first: 100) {
        nodes {
          id
          content {
            __typename
            ... on Issue {
              number
              title
              url
            }
            ... on DraftIssue {
              title
              body
            }
            ... on PullRequest {
              number
              title
              url
            }
          }
          fieldValues(first: 50) {
            nodes {
              __typename
              ... on ProjectV2ItemFieldTextValue {
                text
                field {
                  ... on ProjectV2FieldCommon { name }
                }
              }
              ... on ProjectV2ItemFieldDateValue {
                date
                field {
                  ... on ProjectV2FieldCommon { name }
                }
              }
              ... on ProjectV2ItemFieldNumberValue {
                number
                field {
                  ... on ProjectV2FieldCommon { name }
                }
              }
              ... on ProjectV2ItemFieldSingleSelectValue {
                name
                field {
                  ... on ProjectV2FieldCommon { name }
                }
              }
              ... on ProjectV2ItemFieldIterationValue {
                title
                startDate
                duration
                field {
                  ... on ProjectV2FieldCommon { name }
                }
              }
              ... on ProjectV2ItemFieldUserValue {
                users(first: 20) {
                  nodes {
                    login
                    name
                  }
                }
                field {
                  ... on ProjectV2FieldCommon { name }
                }
              }
              ... on ProjectV2ItemFieldLabelValue {
                labels(first: 30) {
                  nodes {
                    name
                  }
                }
                field {
                  ... on ProjectV2FieldCommon { name }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""


def inspect_github_project(owner: str, project_number: int, output_dir: Path) -> Path:
    """Consulta campos e itens do Project e salva o retorno GraphQL em JSON."""
    gh = shutil.which("gh")
    if not gh:
        raise RuntimeError(
            "GitHub CLI (gh) não foi encontrado. Instale-o e execute 'gh auth login'."
        )

    auth = subprocess.run(
        [gh, "auth", "status"],
        capture_output=True,
        text=True,
    )
    if auth.returncode != 0:
        details = (auth.stderr or auth.stdout).strip()
        raise RuntimeError(
            "GitHub CLI não está autenticado. Execute 'gh auth login'.\n" + details
        )

    command = [
        gh, "api", "graphql",
        "-f", f"query={PROJECT_INSPECTION_QUERY}",
        "-F", f"owner={owner}",
        "-F", f"number={project_number}",
    ]
    print(f"Consultando GitHub Projects: {owner} / Project #{project_number} ...")
    result = subprocess.run(command, capture_output=True, text=True)

    if result.returncode != 0:
        details = (result.stderr or result.stdout).strip()
        raise RuntimeError(
            "Falha na consulta ao GitHub Projects.\n"
            "Verifique se o Project é da organização informada e se sua conta "
            "tem permissão de leitura.\n" + details
        )

    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("O GitHub CLI retornou uma resposta que não é JSON válido.") from exc

    if payload.get("errors"):
        messages = "\\n".join(error.get("message", str(error)) for error in payload["errors"])
        raise RuntimeError("Erro GraphQL do GitHub:\\n" + messages)

    project = (
        payload.get("data", {})
        .get("organization", {})
        .get("projectV2")
    )
    if not project:
        raise RuntimeError(
            f"Project #{project_number} não encontrado na organização {owner}."
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    output_file = output_dir / f"github_project_{project_number}_inspection.json"
    output_file.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"\\nProjeto: {project.get('title')}")
    print(f"URL: {project.get('url')}")
    print("\\nCAMPOS DO PROJECT")
    for field in project.get("fields", {}).get("nodes", []):
        if not field:
            continue
        print(f"  - {field.get('name', '(sem nome)')} [{field.get('__typename')}]")
        options = field.get("options") or []
        if options:
            print("      Opções: " + ", ".join(option["name"] for option in options))
        iterations = field.get("configuration", {}).get("iterations") or []
        if iterations:
            print("      Iterações: " + ", ".join(item["title"] for item in iterations))

    print("\\nITENS DO PROJECT")
    items = project.get("items", {}).get("nodes", [])
    for item in items:
        content = item.get("content") or {}
        title = content.get("title", "(item sem título)")
        kind = content.get("__typename", "Item")
        number = content.get("number")
        label = f"#{number} " if number else ""
        print(f"  {label}{title} [{kind}]")

        values = item.get("fieldValues", {}).get("nodes", [])
        for value in values:
            if not value:
                continue
            typename = value.get("__typename", "")
            field_name = (value.get("field") or {}).get("name", "")
            if not field_name:
                continue

            if typename == "ProjectV2ItemFieldUserValue":
                users = value.get("users", {}).get("nodes", [])
                rendered = ", ".join(
                    user.get("name") or user.get("login", "") for user in users
                )
            elif typename == "ProjectV2ItemFieldLabelValue":
                labels = value.get("labels", {}).get("nodes", [])
                rendered = ", ".join(label.get("name", "") for label in labels)
            else:
                rendered = next(
                    (
                        str(value[key]) for key in
                        ("text", "date", "number", "name", "title")
                        if value.get(key) is not None
                    ),
                    "",
                )
            if rendered:
                print(f"      {field_name}: {rendered}")

    print(f"\\nJSON completo salvo em: {output_file}")
    print(
        f"Itens retornados: {len(items)} (consulta inicial limitada aos primeiros 100)."
    )
    return output_file


# ---------------------------------------------------------------------------
# Sincronização do cronograma com GitHub Projects.
# Apenas itens classificados como atividade ou defeito entram no cronograma.
# Fases, entregas, épicos, pacotes de trabalho e histórias de usuário não são
# atividades executáveis e, portanto, permanecem fora desta tabela.
# ---------------------------------------------------------------------------

CRONOGRAMA_BEGIN = "<!-- PI1:BEGIN CRONOGRAMA -->"
CRONOGRAMA_END = "<!-- PI1:END CRONOGRAMA -->"


def _item_field_values(item: dict) -> dict:
    """Indexa os valores de campos de um item pelo nome do campo."""
    result = {}
    for value in item.get("fieldValues", {}).get("nodes", []):
        if not value:
            continue
        field_name = (value.get("field") or {}).get("name")
        if field_name:
            result[field_name] = value
    return result


def _markdown_cell(value: object) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _date_field(fields: dict, name: str) -> str:
    value = fields.get(name, {})
    return value.get("date", "") if value else ""


def build_cronograma_markdown(project: dict) -> str:
    """Monta a tabela do cronograma com dados efetivamente disponíveis."""
    rows = []
    for item in project.get("items", {}).get("nodes", []):
        content = item.get("content") or {}
        if content.get("__typename") not in ("Issue", "DraftIssue", "PullRequest"):
            continue
        fields = _item_field_values(item)
        labels_value = fields.get("Labels", {})
        labels = [
            label.get("name", "").strip().casefold()
            for label in labels_value.get("labels", {}).get("nodes", [])
        ]
        if not ({"atividade", "defeito"} & set(labels)):
            continue

        title = content.get("title") or fields.get("Title", {}).get("text") or "(sem título)"
        number = content.get("number")
        url = content.get("url")
        task = f"[{title}]({url})" if url else title
        if number is not None:
            identifier = f"#{number}"
        else:
            identifier = str(item.get("id", ""))[-8:]

        users = fields.get("Assignees", {}).get("users", {}).get("nodes", [])
        assignees = ", ".join(
            user.get("name") or user.get("login", "") for user in users
        )
        status = fields.get("Status", {}).get("name", "")

        # O subsistema só é preenchido quando existe um rótulo explícito.
        subsystem_names = {"estrutura": "Estrutura", "energia": "Energia",
                           "hardware": "Hardware", "software": "Software"}
        subsystem = next(
            (subsystem_names[label] for label in labels if label in subsystem_names),
            "Não definido",
        )
        start = _date_field(fields, "Start date")
        end = _date_field(fields, "Target date")
        priority = fields.get("Priority", {}).get("name", "")

        rows.append([
            identifier, task, subsystem, assignees, "", start, end, "", status, priority
        ])

    # Ordenação estável por número de issue quando disponível.
    def sort_key(row):
        match = re.search(r"\d+", row[0])
        return (0, int(match.group())) if match else (1, row[0])
    rows.sort(key=sort_key)

    lines = [
        CRONOGRAMA_BEGIN,
        "<!-- Conteúdo gerado pelo PI1 Toolkit a partir do GitHub Projects. -->",
        "<!-- Predecessor e percentual de execução não são inferidos automaticamente. -->",
        "| ID | Tarefa | Subsistema | Responsável(is) | Predecessor(es) | Início | Conclusão | % execução | Status | Prioridade |",
        "|---|---|---|---|---|---|---|---:|---|---|",
    ]
    for row in rows:
        lines.append("| " + " | ".join(_markdown_cell(value) for value in row) + " |")
    if not rows:
        lines.append("| — | Nenhuma issue com rótulo `atividade` ou `defeito` encontrada. | — | — | — | — | — | — | — | — |")
    lines.append(CRONOGRAMA_END)
    return "\n".join(lines)


def update_markdown_section(path: Path, begin: str, end: str, generated: str) -> bool:
    """Atualiza somente a seção marcada; preserva todo o conteúdo externo."""
    original = path.read_text(encoding="utf-8") if path.exists() else ""
    begin_count, end_count = original.count(begin), original.count(end)
    if begin_count != end_count or begin_count > 1:
        raise RuntimeError(
            f"Marcadores de sincronização inconsistentes em {path.name}. "
            "Revise os comentários PI1:BEGIN/END antes de sincronizar."
        )
    if begin_count == 1:
        pattern = re.compile(re.escape(begin) + r".*?" + re.escape(end), re.S)
        updated = pattern.sub(lambda _: generated, original, count=1)
    else:
        separator = "\n\n" if original.strip() else ""
        updated = original.rstrip() + separator + generated + "\n"
    if updated == original:
        print(f"Sem alterações: {path}")
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(updated, encoding="utf-8")
    print(f"Atualizado: {path}")
    return True


def sync_cronograma(owner: str, project_number: int, output_dir: Path, docs_dir: Path) -> Path:
    """Consulta o Project e atualiza a seção automatizada do cronograma."""
    inspection_file = inspect_github_project(owner, project_number, output_dir)
    payload = json.loads(inspection_file.read_text(encoding="utf-8"))
    project = payload.get("data", {}).get("organization", {}).get("projectV2")
    if not project:
        raise RuntimeError("A resposta não contém os dados do GitHub Project.")
    destination = docs_dir / "5 - Cronograma.md"
    generated = build_cronograma_markdown(project)
    update_markdown_section(destination, CRONOGRAMA_BEGIN, CRONOGRAMA_END, generated)
    return destination


# ---------------------------------------------------------------------------
# Geração do diagrama da Estrutura Analítica do Produto (PBS) a partir de CSV.
# ---------------------------------------------------------------------------

def update_eap_markdown_image(markdown_path: Path) -> None:
    """Substitui a figura genérica do template pela imagem local gerada."""
    markdown = markdown_path.read_text(encoding="utf-8")
    markdown = markdown.replace("- Inserir a imagem da representação da EAP.\n", "")
    image = "![Diagrama da Estrutura Analítica do Produto](figs/diagrama_eap.png){width=100%}"

    # Substitui o parágrafo explicativo e a imagem genérica do template.
    markdown = re.sub(
        r"\nA figura abaixo ilustra uma EAP genérica[^\n]*:\s*\n\s*!\[[^\]]*\]\([^\n]*\)",
        "\n" + image,
        markdown,
        count=1,
    )

    # Também corrige templates que já tenham o texto removido, mas ainda
    # contenham a imagem genérica do exemplo.
    markdown = re.sub(
        r"!\[[^\]]*\]\(https?://github\.com/fcte-pi1/template/blob/main/docs/figs/[^\n]*\)",
        image,
        markdown,
        count=1,
    )

    # Se não havia imagem no template, acrescenta a referência ao final.
    if "figs/diagrama_eap.png" not in markdown:
        markdown = markdown.rstrip() + "\n\n" + image + "\n"
    markdown_path.write_text(markdown, encoding="utf-8")
    print(f"Referência da imagem atualizada em: {markdown_path}")


def generate_eap_image(docs_dir: Path, output_dir: Path) -> Path:
    """Gera o diagrama hierárquico da EAP (produto) usando um CSV tabulado."""
    try:
        import pandas as pd
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import matplotlib.patches as patches
    except ImportError as exc:
        raise RuntimeError(
            "A geração da imagem da EAP requer pandas e Matplotlib. Instale com: "
            "python -m pip install pandas matplotlib"
        ) from exc

    candidates = [docs_dir / "eap.csv", docs_dir / "EAP.csv"]
    csv_path = next((candidate for candidate in candidates if candidate.is_file()), None)
    if csv_path is None:
        raise FileNotFoundError(
            "CSV da EAP não encontrado. Salve o arquivo como 'docs/EAP.csv'."
        )

    # O arquivo da EAP usa TAB como separador e possui cabeçalho na primeira linha.
    # Todas as colunas são texto: códigos como 1.1.1 devem ser preservados.
    df = pd.read_csv(csv_path, sep="\t", encoding="utf-8-sig", dtype=str).fillna("")
    df.columns = df.columns.str.strip()
    required = {"EAP", "Title", "Nível", "Função principal"}
    missing = required - set(df.columns)
    if missing:
        raise ValueError(
            "Colunas ausentes no CSV da EAP: " + ", ".join(sorted(missing))
        )

    for column in df.columns:
        df[column] = df[column].astype(str).str.strip()

    rows = [row for row in df.to_dict(orient="records") if row["EAP"]]

    products = [row for row in rows if row["Nível"].casefold() == "produto"]
    subsystems = sorted(
        [row for row in rows if row["Nível"].casefold() == "subsistema"],
        key=lambda row: tuple(int(part) if part.isdigit() else part
                              for part in row["EAP"].split(".")),
    )
    if len(products) != 1:
        raise ValueError(f"O CSV deve conter exatamente um Produto; encontrados: {len(products)}.")
    if not subsystems:
        raise ValueError("O CSV deve conter ao menos um item de nível 'Subsistema'.")

    product = products[0]
    components_by_subsystem = {}
    for subsystem in subsystems:
        code = subsystem["EAP"]
        components = [row for row in rows
                      if row["Nível"].casefold() == "componente"
                      and row["EAP"].startswith(code + ".")]
        components.sort(key=lambda row: tuple(
            int(part) if part.isdigit() else part for part in row["EAP"].split(".")
        ))
        components_by_subsystem[code] = components

    # Parâmetros visuais equivalentes ao eap.py fornecido, com dimensões
    # calculadas conforme a quantidade de subsistemas e componentes do CSV.
    fonte_titulo, fonte_funcao = 18.0, 15.0
    comprimento_seta, largura_caixa, altura_caixa = 0.65, 4.65, 1.05
    espaco_y, espaco_entre_cols = 0.35, 0.65
    passo_coluna = largura_caixa + comprimento_seta + espaco_entre_cols
    margem_x = 0.6
    largura_total = max(2 * margem_x + largura_caixa,
                        2 * margem_x + (len(subsystems) - 1) * passo_coluna + largura_caixa + 0.9)
    max_components = max(len(items) for items in components_by_subsystem.values())
    y_product = max_components * (altura_caixa + espaco_y) + altura_caixa + 3.5
    altura_total = y_product + 1.0

    fig, ax = plt.subplots(figsize=(largura_total, altura_total), dpi=300)
    ax.set_xlim(0, largura_total)
    ax.set_ylim(0, altura_total)
    ax.axis("off")

    line_color = "#4A5568"
    colors = {
        "Produto": {"bg": "#1B365D", "fg": "white", "border": "#1B365D"},
        "Subsistema": {"bg": "#2C5E8A", "fg": "white", "border": "#2C5E8A"},
        "Componente": {"bg": "#EBF3FA", "fg": "#1A202C", "border": "#2C5E8A"},
    }

    def draw_box(x_center, y_center, item, level):
        style = colors[level]
        x_left, y_bottom = x_center - largura_caixa / 2, y_center - altura_caixa / 2
        box = patches.FancyBboxPatch(
            (x_left, y_bottom), largura_caixa, altura_caixa,
            boxstyle="round,pad=0.03,rounding_size=0.12",
            facecolor=style["bg"], edgecolor=style["border"], linewidth=1.6, zorder=3,
        )
        ax.add_patch(box)
        title = f"{item['EAP']} - {item['Title']}"
        title_fontsize = max(12.0, fonte_titulo - max(0, len(title) - 30) * 0.35)
        ax.text(x_center, y_center + 0.19, title, ha="center", va="center",
                fontsize=title_fontsize, fontweight="bold", color=style["fg"],
                family="sans-serif", zorder=4)
        ax.text(x_center, y_center - 0.21, item["Função principal"],
                ha="center", va="center", fontsize=fonte_funcao,
                color=style["fg"], family="sans-serif", zorder=4)

    x_product, y_product = largura_total / 2, altura_total - 0.9
    draw_box(x_product, y_product, product, "Produto")
    x_columns = [margem_x + largura_caixa / 2 + i * passo_coluna
                 for i in range(len(subsystems))]
    y_subsystem = y_product - altura_caixa - 1.1
    y_bus = (y_product - altura_caixa / 2 + y_subsystem + altura_caixa / 2) / 2
    ax.plot([x_product, x_product], [y_product - altura_caixa / 2, y_bus],
            color=line_color, lw=1.8, zorder=1)
    ax.plot([min(x_columns), max(x_columns)], [y_bus, y_bus],
            color=line_color, lw=1.8, zorder=1)

    for index, subsystem in enumerate(subsystems):
        cx = x_columns[index]
        code = subsystem["EAP"]
        ax.annotate("", xy=(cx, y_subsystem + altura_caixa / 2 + 0.03),
                    xytext=(cx, y_bus),
                    arrowprops=dict(arrowstyle="-|>", color=line_color, lw=1.8,
                                    mutation_scale=32, shrinkA=0, shrinkB=0), zorder=2)
        draw_box(cx, y_subsystem, subsystem, "Subsistema")

        x_trunk = (cx - largura_caixa / 2) + 0.22
        x_component_edge = x_trunk + comprimento_seta
        x_component = x_component_edge + largura_caixa / 2 + 0.03
        y_current = y_subsystem - altura_caixa - espaco_y - 0.15
        last_y = y_current
        for component in components_by_subsystem[code]:
            draw_box(x_component, y_current, component, "Componente")
            ax.annotate("", xy=(x_component_edge, y_current), xytext=(x_trunk, y_current),
                        arrowprops=dict(arrowstyle="-|>", color=line_color, lw=1.6,
                                        mutation_scale=30, shrinkA=0, shrinkB=0), zorder=4)
            last_y = y_current
            y_current -= altura_caixa + espaco_y
        if components_by_subsystem[code]:
            ax.plot([x_trunk, x_trunk],
                    [y_subsystem - altura_caixa / 2, last_y],
                    color=line_color, lw=1.6, zorder=1)

    output_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / "diagrama_eap.png"
    fig.tight_layout(pad=0.3)
    fig.savefig(output, dpi=300, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    print(f"Diagrama da EAP gerado: {output}")
    print(f"CSV utilizado: {csv_path}")
    return output


# ---------------------------------------------------------------------------
# Interface de linha de comando.
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Ferramentas locais de documentação do Projeto Integrador 1."
    )
    parser.add_argument(
        "--output-dir",
        default="docs/build",
        help="Diretório dos arquivos gerados (padrão: docs/build/).",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    pdf_parser = subparsers.add_parser(
        "pdf", help="Gera PDFs dos documentos Markdown."
    )
    pdf_parser.add_argument(
        "documents",
        nargs="+",
        help="Identificadores dos documentos (ex.: 1 4.1 7.5) ou all.",
    )

    subparsers.add_parser("clean", help="Remove PDFs gerados para esta equipe.")
    subparsers.add_parser("info", help="Exibe os dados identificados no nome do repositório.")
    subparsers.add_parser(
        "list", help="Lista os documentos e seus identificadores de compilação."
    )

    inspect_parser = subparsers.add_parser(
        "project-inspect",
        help="Inspeciona campos e itens de um GitHub Projects da organização.",
    )
    inspect_parser.add_argument(
        "--owner", default="fcte-pi1",
        help="Organização GitHub (padrão: fcte-pi1).",
    )
    inspect_parser.add_argument(
        "--number", type=int, default=73,
        help="Número do GitHub Project (padrão: 73).",
    )

    for command_name, help_text in (
        ("cronograma", "Sincroniza o cronograma com o GitHub Projects."),
        ("sync", "Sincroniza o cronograma com o GitHub Projects."),
    ):
        sync_parser = subparsers.add_parser(command_name, help=help_text)
        sync_parser.add_argument("--owner", default="fcte-pi1", help="Organização GitHub.")
        sync_parser.add_argument("--number", type=int, default=73, help="Número do Project.")

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    try:
        root, info, docs_dir = load_context()
        output_dir = (root / args.output_dir).resolve()

        if args.command == "info":
            print(f"Repositório : {info.repository_name}")
            print(f"Disciplina  : PI1 {info.course_term}")
            print(f"Professor   : {info.professor}")
            print(f"Grupo       : {info.group}")
            print(f"Prefixo PDF : {info.prefix}")
            print(f"Documentos  : {docs_dir}")
            print(f"Saída       : {output_dir}")
            return 0

        if args.command == "list":
            for doc in DOCUMENTS:
                orientation = "paisagem" if doc.landscape else "retrato"
                print(f"{doc.identifier:>4}  {doc.source} [{orientation}]")
            return 0

        if args.command == "clean":
            clean_pdfs(output_dir, info)
            return 0

        if args.command == "project-inspect":
            inspect_github_project(args.owner, args.number, output_dir)
            return 0

        if args.command in ("cronograma", "sync"):
            sync_cronograma(args.owner, args.number, output_dir, docs_dir)
            return 0

        if args.command == "pdf":
            compile_pdfs(args.documents, docs_dir, output_dir, info)
            return 0

        parser.error("Comando não reconhecido.")

    except (RuntimeError, ValueError, FileNotFoundError, subprocess.CalledProcessError) as exc:
        print(f"Erro: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


##############################################################

# #!/usr/bin/env python3
# """
# PI1 Toolkit - ferramenta local para os repositórios do Projeto Integrador 1.

# Requisitos:
#   - Python 3.9+
#   - Pandoc instalado e disponível no PATH.
#   - Repositório Git com nome no padrão:
#       2026.2_PI1_Grupo1_Diogo
#       2026_2_PI1_Grupo02_Bruno

# Uso:
#   python toolkit_proj_integrador.py --help
#   python toolkit_proj_integrador.py pdf all
#   python toolkit_proj_integrador.py pdf 1 4.1 7.5
#   python toolkit_proj_integrador.py clean
#   python toolkit_proj_integrador.py info

# A sincronização do cronograma usa GitHub Projects via GitHub CLI (gh).
# """

# from __future__ import annotations

# import argparse
# import re
# import shutil
# import subprocess
# import sys
# import html
# import hashlib
# import mimetypes
# import json
# import tempfile
# import urllib.request
# import urllib.parse
# import urllib.error
# from dataclasses import dataclass
# from pathlib import Path
# from typing import Iterable, Optional


# # ---------------------------------------------------------------------------
# # Configuração dos documentos: receitas e nomes preservados do Makefile.
# # ---------------------------------------------------------------------------

# @dataclass(frozen=True)
# class Document:
#     identifier: str
#     source: str
#     suffix: str
#     landscape: bool = False


# DOCUMENTS = [
#     Document("1", "1 - TAP.md", "01_TAP"),
#     Document("2", "2 - Requisitos.md", "02_Requisitos"),
#     Document("3", "3 - EAP.md", "03_EAP"),
#     Document("4.1", "4.1 - Projeto conceitual de estruturas.md", "04_Estruturas"),
#     Document("4.2", "4.2 - Projeto conceitual de energia.md", "04_Energia"),
#     Document("4.3", "4.3 - Projeto conceitual de hardware.md", "04_Hardware"),
#     Document("4.4", "4.4 - Projeto conceitual de software.md", "04_Software"),
#     Document("5", "5 - Cronograma.md", "05_Cronograma", True),
#     Document("6", "6 - Orçamento.md", "06_Orcamento"),
#     Document("7.1", "7.1 - Testes de estrutura.md", "07_Estruturas", True),
#     Document("7.2", "7.2 - Testes de energia.md", "07_Energia", True),
#     Document("7.3", "7.3 - Testes de hardware.md", "07_Hardware", True),
#     Document("7.4", "7.4 - Testes de software.md", "07_Software", True),
#     Document("7.5", "7.5 - Testes de integração.md", "07_Integracao", True),
#     Document("8", "8 - Avaliação de desempenho.md", "08_Avaliacao_desempenho"),
#     Document("9", "9 - Relatório de encerramento do projeto.md", "09_Encerramento"),
# ]

# PANDOC_BASE_ARGS = [
#     "-V", "geometry:margin=0.8in",
#     "-V", "geometry:a4paper",
# ]


# # ---------------------------------------------------------------------------
# # Identificação automática da equipe pelo nome do repositório.
# # ---------------------------------------------------------------------------

# REPOSITORY_PATTERN = re.compile(
#     r"^(?P<year>20\d{2})[._](?P<semester>[12])_PI1_"
#     r"Grupo(?P<group>\d+)_(?P<professor>.+)$",
#     re.IGNORECASE,
# )


# @dataclass(frozen=True)
# class RepositoryInfo:
#     repository_name: str
#     year: int
#     semester: int
#     group: int
#     professor: str

#     @property
#     def prefix(self) -> str:
#         return f"Prof_{self.professor}_Grupo_{self.group}"

#     @property
#     def course_term(self) -> str:
#         return f"{self.year}.{self.semester}"


# def find_repository_root(start: Optional[Path] = None) -> Path:
#     """Localiza a raiz Git, subindo a partir do diretório atual."""
#     current = (start or Path.cwd()).resolve()
#     for candidate in (current, *current.parents):
#         if (candidate / ".git").exists():
#             return candidate
#     raise RuntimeError(
#         "Não foi possível localizar a raiz do repositório Git. "
#         "Execute o PI1 Toolkit dentro de um clone do repositório da equipe."
#     )


# def get_repository_name(root: Path) -> str:
#     """Obtém o nome do repositório pelo diretório raiz."""
#     result = subprocess.run(
#         ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
#         capture_output=True, text=True, check=True,
#     )
#     return Path(result.stdout.strip()).name


# def parse_repository_info(repository_name: str) -> RepositoryInfo:
#     match = REPOSITORY_PATTERN.match(repository_name)
#     if not match:
#         raise ValueError(
#             f"Nome de repositório não reconhecido: {repository_name!r}.\n"
#             "Padrões aceitos: 2026.2_PI1_Grupo1_Diogo ou "
#             "2026_2_PI1_Grupo02_Bruno."
#         )

#     return RepositoryInfo(
#         repository_name=repository_name,
#         year=int(match.group("year")),
#         semester=int(match.group("semester")),
#         group=int(match.group("group")),
#         professor=match.group("professor").strip(),
#     )


# def load_context() -> tuple[Path, RepositoryInfo, Path]:
#     root = find_repository_root()
#     repo_name = get_repository_name(root)
#     info = parse_repository_info(repo_name)

#     # Os arquivos Markdown ficam em docs/. Se o script for executado a partir
#     # de dentro de docs/, a raiz Git continua sendo detectada corretamente.
#     docs_dir = root / "docs"
#     if not docs_dir.is_dir():
#         raise RuntimeError(f"A pasta de documentação não foi encontrada: {docs_dir}")

#     return root, info, docs_dir




# # ---------------------------------------------------------------------------
# # Preparação de imagens para o Pandoc.
# #
# # O Pandoc não converte tags HTML <img> para imagens em PDF (LaTeX).
# # Além disso, imagens remotas precisam ser baixadas antes da compilação.
# # Esta rotina converte <img> em Markdown e disponibiliza imagens locais
# # temporárias, sem alterar os arquivos .md originais.
# # ---------------------------------------------------------------------------

# HTML_IMAGE_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
# HTML_FIGURE_TAG_RE = re.compile(r"</?(?:figure|figcaption)\b[^>]*>", re.IGNORECASE)
# MARKDOWN_IMAGE_RE = re.compile(
#     r"!\[(?P<alt>[^\]]*)\]\((?P<destination><[^>]+>|[^)\s]+)(?P<title>\s+['\"][^'\"]*['\"])?\)"
# )


# def _html_attribute(tag: str, attribute: str) -> Optional[str]:
#     match = re.search(
#         rf"\b{re.escape(attribute)}\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))",
#         tag,
#         flags=re.IGNORECASE,
#     )
#     if not match:
#         return None
#     return next((value for value in match.groups() if value is not None), None)


# def convert_html_images(markdown: str) -> str:
#     """Converte tags HTML <img> em imagens Markdown compreendidas pelo Pandoc."""

#     def replace_image(match: re.Match) -> str:
#         tag = match.group(0)
#         image_src = _html_attribute(tag, "src")
#         if not image_src:
#             return ""

#         alt = html.unescape(_html_attribute(tag, "alt") or "")
#         width = _html_attribute(tag, "width")
#         style = _html_attribute(tag, "style") or ""

#         attributes = ""
#         if width:
#             width = width.strip()
#             # O template usa width="450" para duas imagens lado a lado.
#             # Em PDF, 450px ocupa cerca de 4,7 polegadas por imagem e faz
#             # a tabela ultrapassar a largura útil da página. Limitamos essas
#             # imagens a 45% da largura do texto para manter as duas colunas.
#             if width.isdigit() or re.fullmatch(r"\\d+(?:\\.\\d+)?\\s*px", width, re.I):
#                 attributes = "{width=45%}"
#             else:
#                 attributes = f"{{width={width}}}"
#         else:
#             style_width = re.search(
#                 r"width\\s*:\\s*(\\d+(?:\\.\\d+)?\\s*(?:px|%|cm|mm|in))",
#                 style,
#                 flags=re.IGNORECASE,
#             )
#             if style_width:
#                 style_value = style_width.group(1).replace(" ", "")
#                 if style_value.lower().endswith("px"):
#                     attributes = "{width=45%}"
#                 else:
#                     attributes = f"{{width={style_value}}}"

#         # Destinos com espaços são delimitados por <...>.
#         destination = html.unescape(image_src.strip())
#         if any(char.isspace() for char in destination):
#             destination = f"<{destination}>"

#         return f"![{alt}]({destination}){attributes}"

#     markdown = HTML_IMAGE_RE.sub(replace_image, markdown)

#     # As tags <figure> e <figcaption> são HTML e não são renderizadas
#     # pelo writer LaTeX do Pandoc. O conteúdo interno é preservado.
#     markdown = HTML_FIGURE_TAG_RE.sub("", markdown)
#     return markdown


# def _download_or_resolve_image(
#     destination: str,
#     docs_dir: Path,
#     asset_dir: Path,
#     downloaded: dict[str, Path],
# ) -> str:
#     """Retorna caminho local absoluto para uma imagem local ou remota."""
#     destination = destination.strip()

#     # Imagens embutidas em data URI são deixadas para o Pandoc.
#     if destination.startswith("data:"):
#         return destination

#     parsed = urllib.parse.urlparse(destination)
#     if parsed.scheme in ("http", "https"):
#         cache_key = destination
#         if cache_key in downloaded:
#             return str(downloaded[cache_key])

#         suffix = Path(urllib.parse.unquote(parsed.path)).suffix
#         if not suffix:
#             suffix = ".img"
#         filename = hashlib.sha256(destination.encode("utf-8")).hexdigest()[:16] + suffix
#         local_path = asset_dir / filename

#         if not local_path.exists():
#             request = urllib.request.Request(
#                 destination,
#                 headers={"User-Agent": "PI1-Toolkit/1.0"},
#             )
#             try:
#                 with urllib.request.urlopen(request, timeout=30) as response:
#                     content = response.read()
#                     content_type = response.headers.get_content_type()
#                 if suffix == ".img":
#                     guessed = mimetypes.guess_extension(content_type)
#                     if guessed:
#                         local_path = asset_dir / (
#                             hashlib.sha256(destination.encode("utf-8")).hexdigest()[:16]
#                             + guessed
#                         )
#                 local_path.write_bytes(content)
#             except (urllib.error.URLError, TimeoutError, OSError) as exc:
#                 raise RuntimeError(
#                     "Não foi possível baixar a imagem remota usada na documentação:\n"
#                     f"  {destination}\n"
#                     "Verifique sua conexão com a internet e se a imagem está pública."
#                 ) from exc

#         downloaded[cache_key] = local_path
#         return str(local_path)

#     # Caminho local: relativo ao arquivo Markdown dentro de docs/.
#     local_source = Path(urllib.parse.unquote(parsed.path))
#     if not local_source.is_absolute():
#         local_source = (docs_dir / local_source).resolve()

#     if not local_source.is_file():
#         raise FileNotFoundError(
#             "Imagem referenciada no Markdown não encontrada:\n"
#             f"  {destination}\n"
#             f"Procurado em: {local_source}"
#         )

#     cache_key = str(local_source)
#     if cache_key in downloaded:
#         return str(downloaded[cache_key])

#     suffix = local_source.suffix or ".img"
#     local_copy = asset_dir / (
#         hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:16] + suffix
#     )
#     if not local_copy.exists():
#         shutil.copy2(local_source, local_copy)
#     downloaded[cache_key] = local_copy
#     return str(local_copy)


# def prepare_markdown_images(
#     source: Path,
#     docs_dir: Path,
#     asset_dir: Path,
# ) -> Path:
#     """
#     Cria uma cópia temporária do Markdown com imagens em caminhos locais.
#     O arquivo original nunca é modificado.
#     """
#     markdown = source.read_text(encoding="utf-8")
#     markdown = convert_html_images(markdown)
#     downloaded: dict[str, Path] = {}

#     def replace_markdown_image(match: re.Match) -> str:
#         alt = match.group("alt")
#         destination = match.group("destination")
#         title = match.group("title") or ""

#         # Pandoc aceita destinos delimitados por <...>.
#         if destination.startswith("<") and destination.endswith(">"):
#             destination = destination[1:-1]

#         local_destination = _download_or_resolve_image(
#             destination, docs_dir, asset_dir, downloaded
#         )
#         return f"![{alt}](<{local_destination}>){title}"

#     markdown = MARKDOWN_IMAGE_RE.sub(replace_markdown_image, markdown)

#     prepared = asset_dir / "documento_para_pdf.md"
#     prepared.write_text(markdown, encoding="utf-8")
#     return prepared


# # ---------------------------------------------------------------------------
# # Compilação PDF: implementação Python equivalente às receitas do Makefile.
# # ---------------------------------------------------------------------------

# def check_pandoc() -> str:
#     executable = shutil.which("pandoc")
#     if not executable:
#         raise RuntimeError(
#             "Pandoc não foi encontrado no PATH.\n"
#             "No Ubuntu/WSL, instale com:\n"
#             "  sudo apt update && sudo apt install pandoc"
#         )
#     return executable


# def select_documents(identifiers: Iterable[str]) -> list[Document]:
#     requested = list(identifiers)
#     if requested == ["all"]:
#         return DOCUMENTS

#     by_id = {doc.identifier: doc for doc in DOCUMENTS}
#     invalid = [item for item in requested if item not in by_id]
#     if invalid:
#         valid = " ".join(doc.identifier for doc in DOCUMENTS)
#         raise ValueError(
#             f"Identificador(es) inválido(s): {', '.join(invalid)}.\n"
#             f"Identificadores disponíveis: {valid} ou all."
#         )

#     # Preserva a ordem original do Makefile, sem duplicar documentos.
#     selected = set(requested)
#     return [doc for doc in DOCUMENTS if doc.identifier in selected]


# def get_current_commit_url(root: Path) -> tuple[str, str]:
#     """Retorna o hash e a URL web do commit HEAD no remoto origin."""
#     commit = subprocess.run(
#         ["git", "-C", str(root), "rev-parse", "HEAD"],
#         capture_output=True, text=True, check=True,
#     ).stdout.strip()
#     remote = subprocess.run(
#         ["git", "-C", str(root), "remote", "get-url", "origin"],
#         capture_output=True, text=True,
#     )
#     if remote.returncode != 0 or not remote.stdout.strip():
#         raise RuntimeError(
#             "Não foi possível obter o remoto 'origin'. Configure o remoto GitHub "
#             "para incluir o link do commit nos PDFs."
#         )

#     remote_url = remote.stdout.strip()
#     # Converte URLs SSH e HTTPS do GitHub para a forma web.
#     ssh_match = re.match(r"git@([^:]+):(.+)$", remote_url)
#     if ssh_match:
#         host, repository = ssh_match.groups()
#         web_base = f"https://{host}/{repository}"
#     else:
#         parsed = urllib.parse.urlparse(remote_url)
#         if parsed.scheme not in ("https", "http") or not parsed.netloc:
#             raise RuntimeError(
#                 f"Formato de remoto não reconhecido para gerar o link do commit: {remote_url}"
#             )
#         web_base = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"

#     web_base = web_base.removesuffix(".git").rstrip("/")
#     return commit, f"{web_base}/commit/{commit}"


# def compile_document(
#     doc: Document,
#     docs_dir: Path,
#     output_dir: Path,
#     info: RepositoryInfo,
#     pandoc: str,
# ) -> Path:
#     source = docs_dir / doc.source
#     if not source.is_file():
#         raise FileNotFoundError(f"Arquivo Markdown não encontrado: {source}")

#     root = find_repository_root(docs_dir)
#     commit, commit_url = get_current_commit_url(root)
#     output_dir.mkdir(parents=True, exist_ok=True)
#     output = output_dir / f"{info.prefix}_{doc.suffix}.pdf"

#     # Prepara uma cópia temporária do Markdown. Isso corrige dois casos:
#     # 1) tags HTML <img> (não renderizadas pelo Pandoc para PDF/LaTeX);
#     # 2) imagens remotas (baixadas para arquivos locais antes da compilação).
#     with tempfile.TemporaryDirectory(prefix="pi1_pdf_") as temporary_directory:
#         asset_dir = Path(temporary_directory)
#         prepared_source = prepare_markdown_images(source, docs_dir, asset_dir)

#         # O link do commit é acrescentado somente à cópia temporária; o Markdown
#         # original permanece inalterado. O rodapé aparece ao final do PDF.
#         with prepared_source.open("a", encoding="utf-8") as markdown_file:
#             markdown_file.write(
#                 "\n\n---\n\n"
#                 f"**Versão do repositório:** "
#                 f"[commit `{commit[:12]}`]({commit_url})\n"
#             )

#         command = [
#             pandoc,
#             *PANDOC_BASE_ARGS,
#         ]
#         if doc.landscape:
#             command.extend(["-V", "geometry:landscape"])

#         command.extend([str(prepared_source), "-o", str(output)])

#         print(f"[PDF] {doc.identifier}: {doc.source}")
#         subprocess.run(command, check=True)

#     print(f"      -> {output.relative_to(root)}")
#     print(f"      Commit: {commit_url}")
#     return output


# def compile_pdfs(
#     identifiers: Iterable[str],
#     docs_dir: Path,
#     output_dir: Path,
#     info: RepositoryInfo,
# ) -> list[Path]:
#     pandoc = check_pandoc()
#     documents = select_documents(identifiers)
#     generated = []

#     for doc in documents:
#         generated.append(
#             compile_document(doc, docs_dir, output_dir, info, pandoc)
#         )

#     print(f"\nConcluído: {len(generated)} PDF(s) gerado(s).")
#     return generated


# def clean_pdfs(output_dir: Path, info: RepositoryInfo) -> int:
#     if not output_dir.exists():
#         print("Não há diretório de saída para limpar.")
#         return 0

#     removed = 0
#     for pdf in output_dir.glob(f"{info.prefix}_*.pdf"):
#         pdf.unlink()
#         print(f"Removido: {pdf.name}")
#         removed += 1

#     print(f"Concluído: {removed} PDF(s) removido(s).")
#     return removed




# # ---------------------------------------------------------------------------
# # Diagnóstico do GitHub Projects (API GraphQL via GitHub CLI).
# # ---------------------------------------------------------------------------

# PROJECT_INSPECTION_QUERY = r"""
# query($owner: String!, $number: Int!) {
#   organization(login: $owner) {
#     projectV2(number: $number) {
#       id
#       title
#       url
#       fields(first: 100) {
#         nodes {
#           __typename
#           ... on ProjectV2FieldCommon {
#             name
#           }
#           ... on ProjectV2SingleSelectField {
#             name
#             options {
#               id
#               name
#             }
#           }
#           ... on ProjectV2IterationField {
#             name
#             configuration {
#               iterations {
#                 id
#                 title
#                 startDate
#                 duration
#               }
#             }
#           }
#         }
#       }
#       items(first: 100) {
#         nodes {
#           id
#           content {
#             __typename
#             ... on Issue {
#               number
#               title
#               url
#             }
#             ... on DraftIssue {
#               title
#               body
#             }
#             ... on PullRequest {
#               number
#               title
#               url
#             }
#           }
#           fieldValues(first: 50) {
#             nodes {
#               __typename
#               ... on ProjectV2ItemFieldTextValue {
#                 text
#                 field {
#                   ... on ProjectV2FieldCommon { name }
#                 }
#               }
#               ... on ProjectV2ItemFieldDateValue {
#                 date
#                 field {
#                   ... on ProjectV2FieldCommon { name }
#                 }
#               }
#               ... on ProjectV2ItemFieldNumberValue {
#                 number
#                 field {
#                   ... on ProjectV2FieldCommon { name }
#                 }
#               }
#               ... on ProjectV2ItemFieldSingleSelectValue {
#                 name
#                 field {
#                   ... on ProjectV2FieldCommon { name }
#                 }
#               }
#               ... on ProjectV2ItemFieldIterationValue {
#                 title
#                 startDate
#                 duration
#                 field {
#                   ... on ProjectV2FieldCommon { name }
#                 }
#               }
#               ... on ProjectV2ItemFieldUserValue {
#                 users(first: 20) {
#                   nodes {
#                     login
#                     name
#                   }
#                 }
#                 field {
#                   ... on ProjectV2FieldCommon { name }
#                 }
#               }
#               ... on ProjectV2ItemFieldLabelValue {
#                 labels(first: 30) {
#                   nodes {
#                     name
#                   }
#                 }
#                 field {
#                   ... on ProjectV2FieldCommon { name }
#                 }
#               }
#             }
#           }
#         }
#       }
#     }
#   }
# }
# """


# def inspect_github_project(owner: str, project_number: int, output_dir: Path) -> Path:
#     """Consulta campos e itens do Project e salva o retorno GraphQL em JSON."""
#     gh = shutil.which("gh")
#     if not gh:
#         raise RuntimeError(
#             "GitHub CLI (gh) não foi encontrado. Instale-o e execute 'gh auth login'."
#         )

#     auth = subprocess.run(
#         [gh, "auth", "status"],
#         capture_output=True,
#         text=True,
#     )
#     if auth.returncode != 0:
#         details = (auth.stderr or auth.stdout).strip()
#         raise RuntimeError(
#             "GitHub CLI não está autenticado. Execute 'gh auth login'.\n" + details
#         )

#     command = [
#         gh, "api", "graphql",
#         "-f", f"query={PROJECT_INSPECTION_QUERY}",
#         "-F", f"owner={owner}",
#         "-F", f"number={project_number}",
#     ]
#     print(f"Consultando GitHub Projects: {owner} / Project #{project_number} ...")
#     result = subprocess.run(command, capture_output=True, text=True)

#     if result.returncode != 0:
#         details = (result.stderr or result.stdout).strip()
#         raise RuntimeError(
#             "Falha na consulta ao GitHub Projects.\n"
#             "Verifique se o Project é da organização informada e se sua conta "
#             "tem permissão de leitura.\n" + details
#         )

#     try:
#         payload = json.loads(result.stdout)
#     except json.JSONDecodeError as exc:
#         raise RuntimeError("O GitHub CLI retornou uma resposta que não é JSON válido.") from exc

#     if payload.get("errors"):
#         messages = "\\n".join(error.get("message", str(error)) for error in payload["errors"])
#         raise RuntimeError("Erro GraphQL do GitHub:\\n" + messages)

#     project = (
#         payload.get("data", {})
#         .get("organization", {})
#         .get("projectV2")
#     )
#     if not project:
#         raise RuntimeError(
#             f"Project #{project_number} não encontrado na organização {owner}."
#         )

#     output_dir.mkdir(parents=True, exist_ok=True)
#     output_file = output_dir / f"github_project_{project_number}_inspection.json"
#     output_file.write_text(
#         json.dumps(payload, ensure_ascii=False, indent=2),
#         encoding="utf-8",
#     )

#     print(f"\\nProjeto: {project.get('title')}")
#     print(f"URL: {project.get('url')}")
#     print("\\nCAMPOS DO PROJECT")
#     for field in project.get("fields", {}).get("nodes", []):
#         if not field:
#             continue
#         print(f"  - {field.get('name', '(sem nome)')} [{field.get('__typename')}]")
#         options = field.get("options") or []
#         if options:
#             print("      Opções: " + ", ".join(option["name"] for option in options))
#         iterations = field.get("configuration", {}).get("iterations") or []
#         if iterations:
#             print("      Iterações: " + ", ".join(item["title"] for item in iterations))

#     print("\\nITENS DO PROJECT")
#     items = project.get("items", {}).get("nodes", [])
#     for item in items:
#         content = item.get("content") or {}
#         title = content.get("title", "(item sem título)")
#         kind = content.get("__typename", "Item")
#         number = content.get("number")
#         label = f"#{number} " if number else ""
#         print(f"  {label}{title} [{kind}]")

#         values = item.get("fieldValues", {}).get("nodes", [])
#         for value in values:
#             if not value:
#                 continue
#             typename = value.get("__typename", "")
#             field_name = (value.get("field") or {}).get("name", "")
#             if not field_name:
#                 continue

#             if typename == "ProjectV2ItemFieldUserValue":
#                 users = value.get("users", {}).get("nodes", [])
#                 rendered = ", ".join(
#                     user.get("name") or user.get("login", "") for user in users
#                 )
#             elif typename == "ProjectV2ItemFieldLabelValue":
#                 labels = value.get("labels", {}).get("nodes", [])
#                 rendered = ", ".join(label.get("name", "") for label in labels)
#             else:
#                 rendered = next(
#                     (
#                         str(value[key]) for key in
#                         ("text", "date", "number", "name", "title")
#                         if value.get(key) is not None
#                     ),
#                     "",
#                 )
#             if rendered:
#                 print(f"      {field_name}: {rendered}")

#     print(f"\\nJSON completo salvo em: {output_file}")
#     print(
#         f"Itens retornados: {len(items)} (consulta inicial limitada aos primeiros 100)."
#     )
#     return output_file


# # ---------------------------------------------------------------------------
# # Sincronização do cronograma com GitHub Projects.
# # Apenas itens classificados como atividade ou defeito entram no cronograma.
# # Fases, entregas, épicos, pacotes de trabalho e histórias de usuário não são
# # atividades executáveis e, portanto, permanecem fora desta tabela.
# # ---------------------------------------------------------------------------

# CRONOGRAMA_BEGIN = "<!-- PI1:BEGIN CRONOGRAMA -->"
# CRONOGRAMA_END = "<!-- PI1:END CRONOGRAMA -->"


# def _item_field_values(item: dict) -> dict:
#     """Indexa os valores de campos de um item pelo nome do campo."""
#     result = {}
#     for value in item.get("fieldValues", {}).get("nodes", []):
#         if not value:
#             continue
#         field_name = (value.get("field") or {}).get("name")
#         if field_name:
#             result[field_name] = value
#     return result


# def _markdown_cell(value: object) -> str:
#     text = "" if value is None else str(value)
#     return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


# def _date_field(fields: dict, name: str) -> str:
#     value = fields.get(name, {})
#     return value.get("date", "") if value else ""


# def build_cronograma_markdown(project: dict) -> str:
#     """Monta a tabela do cronograma com dados efetivamente disponíveis."""
#     rows = []
#     for item in project.get("items", {}).get("nodes", []):
#         content = item.get("content") or {}
#         if content.get("__typename") not in ("Issue", "DraftIssue", "PullRequest"):
#             continue
#         fields = _item_field_values(item)
#         labels_value = fields.get("Labels", {})
#         labels = [
#             label.get("name", "").strip().casefold()
#             for label in labels_value.get("labels", {}).get("nodes", [])
#         ]
#         if not ({"atividade", "defeito"} & set(labels)):
#             continue

#         title = content.get("title") or fields.get("Title", {}).get("text") or "(sem título)"
#         number = content.get("number")
#         url = content.get("url")
#         task = f"[{title}]({url})" if url else title
#         if number is not None:
#             identifier = f"#{number}"
#         else:
#             identifier = str(item.get("id", ""))[-8:]

#         users = fields.get("Assignees", {}).get("users", {}).get("nodes", [])
#         assignees = ", ".join(
#             user.get("name") or user.get("login", "") for user in users
#         )
#         status = fields.get("Status", {}).get("name", "")

#         # O subsistema só é preenchido quando existe um rótulo explícito.
#         subsystem_names = {"estrutura": "Estrutura", "energia": "Energia",
#                            "hardware": "Hardware", "software": "Software"}
#         subsystem = next(
#             (subsystem_names[label] for label in labels if label in subsystem_names),
#             "Não definido",
#         )
#         start = _date_field(fields, "Start date")
#         end = _date_field(fields, "Target date")
#         priority = fields.get("Priority", {}).get("name", "")

#         rows.append([
#             identifier, task, subsystem, assignees, "", start, end, "", status, priority
#         ])

#     # Ordenação estável por número de issue quando disponível.
#     def sort_key(row):
#         match = re.search(r"\d+", row[0])
#         return (0, int(match.group())) if match else (1, row[0])
#     rows.sort(key=sort_key)

#     lines = [
#         CRONOGRAMA_BEGIN,
#         "<!-- Conteúdo gerado pelo PI1 Toolkit a partir do GitHub Projects. -->",
#         "<!-- Predecessor e percentual de execução não são inferidos automaticamente. -->",
#         "| ID | Tarefa | Subsistema | Responsável(is) | Predecessor(es) | Início | Conclusão | % execução | Status | Prioridade |",
#         "|---|---|---|---|---|---|---|---:|---|---|",
#     ]
#     for row in rows:
#         lines.append("| " + " | ".join(_markdown_cell(value) for value in row) + " |")
#     if not rows:
#         lines.append("| — | Nenhuma issue com rótulo `atividade` ou `defeito` encontrada. | — | — | — | — | — | — | — | — |")
#     lines.append(CRONOGRAMA_END)
#     return "\n".join(lines)


# def update_markdown_section(path: Path, begin: str, end: str, generated: str) -> bool:
#     """Atualiza somente a seção marcada; preserva todo o conteúdo externo."""
#     original = path.read_text(encoding="utf-8") if path.exists() else ""
#     begin_count, end_count = original.count(begin), original.count(end)
#     if begin_count != end_count or begin_count > 1:
#         raise RuntimeError(
#             f"Marcadores de sincronização inconsistentes em {path.name}. "
#             "Revise os comentários PI1:BEGIN/END antes de sincronizar."
#         )
#     if begin_count == 1:
#         pattern = re.compile(re.escape(begin) + r".*?" + re.escape(end), re.S)
#         updated = pattern.sub(lambda _: generated, original, count=1)
#     else:
#         separator = "\n\n" if original.strip() else ""
#         updated = original.rstrip() + separator + generated + "\n"
#     if updated == original:
#         print(f"Sem alterações: {path}")
#         return False
#     path.parent.mkdir(parents=True, exist_ok=True)
#     path.write_text(updated, encoding="utf-8")
#     print(f"Atualizado: {path}")
#     return True


# def sync_cronograma(owner: str, project_number: int, output_dir: Path, docs_dir: Path) -> Path:
#     """Consulta o Project e atualiza a seção automatizada do cronograma."""
#     inspection_file = inspect_github_project(owner, project_number, output_dir)
#     payload = json.loads(inspection_file.read_text(encoding="utf-8"))
#     project = payload.get("data", {}).get("organization", {}).get("projectV2")
#     if not project:
#         raise RuntimeError("A resposta não contém os dados do GitHub Project.")
#     destination = docs_dir / "5 - Cronograma.md"
#     generated = build_cronograma_markdown(project)
#     update_markdown_section(destination, CRONOGRAMA_BEGIN, CRONOGRAMA_END, generated)
#     return destination


# # ---------------------------------------------------------------------------
# # Interface de linha de comando.
# # ---------------------------------------------------------------------------

# def build_parser() -> argparse.ArgumentParser:
#     parser = argparse.ArgumentParser(
#         description="Ferramentas locais de documentação do Projeto Integrador 1."
#     )
#     parser.add_argument(
#         "--output-dir",
#         default="docs/build",
#         help="Diretório dos arquivos gerados (padrão: docs/build/).",
#     )

#     subparsers = parser.add_subparsers(dest="command", required=True)

#     pdf_parser = subparsers.add_parser(
#         "pdf", help="Gera PDFs dos documentos Markdown."
#     )
#     pdf_parser.add_argument(
#         "documents",
#         nargs="+",
#         help="Identificadores dos documentos (ex.: 1 4.1 7.5) ou all.",
#     )

#     subparsers.add_parser("clean", help="Remove PDFs gerados para esta equipe.")
#     subparsers.add_parser("info", help="Exibe os dados identificados no nome do repositório.")
#     subparsers.add_parser(
#         "list", help="Lista os documentos e seus identificadores de compilação."
#     )

#     inspect_parser = subparsers.add_parser(
#         "project-inspect",
#         help="Inspeciona campos e itens de um GitHub Projects da organização.",
#     )
#     inspect_parser.add_argument(
#         "--owner", default="fcte-pi1",
#         help="Organização GitHub (padrão: fcte-pi1).",
#     )
#     inspect_parser.add_argument(
#         "--number", type=int, default=73,
#         help="Número do GitHub Project (padrão: 73).",
#     )

#     for command_name, help_text in (
#         ("cronograma", "Sincroniza o cronograma com o GitHub Projects."),
#         ("sync", "Sincroniza o cronograma com o GitHub Projects."),
#     ):
#         sync_parser = subparsers.add_parser(command_name, help=help_text)
#         sync_parser.add_argument("--owner", default="fcte-pi1", help="Organização GitHub.")
#         sync_parser.add_argument("--number", type=int, default=73, help="Número do Project.")

#     return parser


# def main() -> int:
#     parser = build_parser()
#     args = parser.parse_args()

#     try:
#         root, info, docs_dir = load_context()
#         output_dir = (root / args.output_dir).resolve()

#         if args.command == "info":
#             print(f"Repositório : {info.repository_name}")
#             print(f"Disciplina  : PI1 {info.course_term}")
#             print(f"Professor   : {info.professor}")
#             print(f"Grupo       : {info.group}")
#             print(f"Prefixo PDF : {info.prefix}")
#             print(f"Documentos  : {docs_dir}")
#             print(f"Saída       : {output_dir}")
#             return 0

#         if args.command == "list":
#             for doc in DOCUMENTS:
#                 orientation = "paisagem" if doc.landscape else "retrato"
#                 print(f"{doc.identifier:>4}  {doc.source} [{orientation}]")
#             return 0

#         if args.command == "clean":
#             clean_pdfs(output_dir, info)
#             return 0

#         if args.command == "project-inspect":
#             inspect_github_project(args.owner, args.number, output_dir)
#             return 0

#         if args.command in ("cronograma", "sync"):
#             sync_cronograma(args.owner, args.number, output_dir, docs_dir)
#             return 0

#         if args.command == "pdf":
#             compile_pdfs(args.documents, docs_dir, output_dir, info)
#             return 0

#         parser.error("Comando não reconhecido.")

#     except (RuntimeError, ValueError, FileNotFoundError, subprocess.CalledProcessError) as exc:
#         print(f"Erro: {exc}", file=sys.stderr)
#         return 1


# if __name__ == "__main__":
#     raise SystemExit(main())


########################################################################


# #!/usr/bin/env python3
# """
# PI1 Toolkit - ferramenta local para os repositórios do Projeto Integrador 1.

# Requisitos:
#   - Python 3.9+
#   - Pandoc instalado e disponível no PATH.
#   - Repositório Git com nome no padrão:
#       2026.2_PI1_Grupo1_Diogo
#       2026_2_PI1_Grupo02_Bruno

# Uso:
#   python toolkit_proj_integrador.py --help
#   python toolkit_proj_integrador.py pdf all
#   python toolkit_proj_integrador.py pdf 1 4.1 7.5
#   python toolkit_proj_integrador.py clean
#   python toolkit_proj_integrador.py info

# A integração com GitHub Projects será acrescentada neste mesmo arquivo depois
# de confirmarmos os nomes e os tipos dos campos do Project utilizado pela turma.
# """

# from __future__ import annotations

# import argparse
# import re
# import shutil
# import subprocess
# import sys
# import html
# import hashlib
# import mimetypes
# import tempfile
# import urllib.request
# import urllib.parse
# import urllib.error
# from dataclasses import dataclass
# from pathlib import Path
# from typing import Iterable, Optional


# # ---------------------------------------------------------------------------
# # Configuração dos documentos: receitas e nomes preservados do Makefile.
# # ---------------------------------------------------------------------------

# @dataclass(frozen=True)
# class Document:
#     identifier: str
#     source: str
#     suffix: str
#     landscape: bool = False


# DOCUMENTS = [
#     Document("1", "1 - TAP.md", "01_TAP"),
#     Document("2", "2 - Requisitos.md", "02_Requisitos"),
#     Document("3", "3 - EAP.md", "03_EAP"),
#     Document("4.1", "4.1 - Projeto conceitual de estruturas.md", "04_Estruturas"),
#     Document("4.2", "4.2 - Projeto conceitual de energia.md", "04_Energia"),
#     Document("4.3", "4.3 - Projeto conceitual de hardware.md", "04_Hardware"),
#     Document("4.4", "4.4 - Projeto conceitual de software.md", "04_Software"),
#     Document("5", "5 - Cronograma.md", "05_Cronograma"),
#     Document("6", "6 - Orçamento.md", "06_Orcamento"),
#     Document("7.1", "7.1 - Testes de estrutura.md", "07_Estruturas", True),
#     Document("7.2", "7.2 - Testes de energia.md", "07_Energia", True),
#     Document("7.3", "7.3 - Testes de hardware.md", "07_Hardware", True),
#     Document("7.4", "7.4 - Testes de software.md", "07_Software", True),
#     Document("7.5", "7.5 - Testes de integração.md", "07_Integracao", True),
#     Document("8", "8 - Avaliação de desempenho.md", "08_Avaliacao_desempenho"),
#     Document("9", "9 - Relatório de encerramento do projeto.md", "09_Encerramento"),
# ]

# PANDOC_BASE_ARGS = [
#     "-V", "geometry:margin=0.8in",
#     "-V", "geometry:a4paper",
# ]


# # ---------------------------------------------------------------------------
# # Identificação automática da equipe pelo nome do repositório.
# # ---------------------------------------------------------------------------

# REPOSITORY_PATTERN = re.compile(
#     r"^(?P<year>20\d{2})[._](?P<semester>[12])_PI1_"
#     r"Grupo(?P<group>\d+)_(?P<professor>.+)$",
#     re.IGNORECASE,
# )


# @dataclass(frozen=True)
# class RepositoryInfo:
#     repository_name: str
#     year: int
#     semester: int
#     group: int
#     professor: str

#     @property
#     def prefix(self) -> str:
#         return f"Prof_{self.professor}_Grupo_{self.group}"

#     @property
#     def course_term(self) -> str:
#         return f"{self.year}.{self.semester}"


# def find_repository_root(start: Optional[Path] = None) -> Path:
#     """Localiza a raiz Git, subindo a partir do diretório atual."""
#     current = (start or Path.cwd()).resolve()
#     for candidate in (current, *current.parents):
#         if (candidate / ".git").exists():
#             return candidate
#     raise RuntimeError(
#         "Não foi possível localizar a raiz do repositório Git. "
#         "Execute o PI1 Toolkit dentro de um clone do repositório da equipe."
#     )


# def get_repository_name(root: Path) -> str:
#     """Obtém o nome do repositório pelo diretório raiz."""
#     result = subprocess.run(
#         ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
#         capture_output=True, text=True, check=True,
#     )
#     return Path(result.stdout.strip()).name


# def parse_repository_info(repository_name: str) -> RepositoryInfo:
#     match = REPOSITORY_PATTERN.match(repository_name)
#     if not match:
#         raise ValueError(
#             f"Nome de repositório não reconhecido: {repository_name!r}.\n"
#             "Padrões aceitos: 2026.2_PI1_Grupo1_Diogo ou "
#             "2026_2_PI1_Grupo02_Bruno."
#         )

#     return RepositoryInfo(
#         repository_name=repository_name,
#         year=int(match.group("year")),
#         semester=int(match.group("semester")),
#         group=int(match.group("group")),
#         professor=match.group("professor").strip(),
#     )


# def load_context() -> tuple[Path, RepositoryInfo, Path]:
#     root = find_repository_root()
#     repo_name = get_repository_name(root)
#     info = parse_repository_info(repo_name)

#     # Os arquivos Markdown ficam em docs/. Se o script for executado a partir
#     # de dentro de docs/, a raiz Git continua sendo detectada corretamente.
#     docs_dir = root / "docs"
#     if not docs_dir.is_dir():
#         raise RuntimeError(f"A pasta de documentação não foi encontrada: {docs_dir}")

#     return root, info, docs_dir




# # ---------------------------------------------------------------------------
# # Preparação de imagens para o Pandoc.
# #
# # O Pandoc não converte tags HTML <img> para imagens em PDF (LaTeX).
# # Além disso, imagens remotas precisam ser baixadas antes da compilação.
# # Esta rotina converte <img> em Markdown e disponibiliza imagens locais
# # temporárias, sem alterar os arquivos .md originais.
# # ---------------------------------------------------------------------------

# HTML_IMAGE_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
# HTML_FIGURE_TAG_RE = re.compile(r"</?(?:figure|figcaption)\b[^>]*>", re.IGNORECASE)
# MARKDOWN_IMAGE_RE = re.compile(
#     r"!\[(?P<alt>[^\]]*)\]\((?P<destination><[^>]+>|[^)\s]+)(?P<title>\s+['\"][^'\"]*['\"])?\)"
# )


# def _html_attribute(tag: str, attribute: str) -> Optional[str]:
#     match = re.search(
#         rf"\b{re.escape(attribute)}\s*=\s*(?:\"([^\"]*)\"|'([^']*)'|([^\s>]+))",
#         tag,
#         flags=re.IGNORECASE,
#     )
#     if not match:
#         return None
#     return next((value for value in match.groups() if value is not None), None)


# def convert_html_images(markdown: str) -> str:
#     """Converte tags HTML <img> em imagens Markdown compreendidas pelo Pandoc."""

#     def replace_image(match: re.Match) -> str:
#         tag = match.group(0)
#         image_src = _html_attribute(tag, "src")
#         if not image_src:
#             return ""

#         alt = html.unescape(_html_attribute(tag, "alt") or "")
#         width = _html_attribute(tag, "width")
#         style = _html_attribute(tag, "style") or ""

#         attributes = ""
#         if width:
#             width = width.strip()
#             # O template usa width="450" para duas imagens lado a lado.
#             # Em PDF, 450px ocupa cerca de 4,7 polegadas por imagem e faz
#             # a tabela ultrapassar a largura útil da página. Limitamos essas
#             # imagens a 45% da largura do texto para manter as duas colunas.
#             if width.isdigit() or re.fullmatch(r"\\d+(?:\\.\\d+)?\\s*px", width, re.I):
#                 attributes = "{width=45%}"
#             else:
#                 attributes = f"{{width={width}}}"
#         else:
#             style_width = re.search(
#                 r"width\\s*:\\s*(\\d+(?:\\.\\d+)?\\s*(?:px|%|cm|mm|in))",
#                 style,
#                 flags=re.IGNORECASE,
#             )
#             if style_width:
#                 style_value = style_width.group(1).replace(" ", "")
#                 if style_value.lower().endswith("px"):
#                     attributes = "{width=45%}"
#                 else:
#                     attributes = f"{{width={style_value}}}"

#         # Destinos com espaços são delimitados por <...>.
#         destination = html.unescape(image_src.strip())
#         if any(char.isspace() for char in destination):
#             destination = f"<{destination}>"

#         return f"![{alt}]({destination}){attributes}"

#     markdown = HTML_IMAGE_RE.sub(replace_image, markdown)

#     # As tags <figure> e <figcaption> são HTML e não são renderizadas
#     # pelo writer LaTeX do Pandoc. O conteúdo interno é preservado.
#     markdown = HTML_FIGURE_TAG_RE.sub("", markdown)
#     return markdown


# def _download_or_resolve_image(
#     destination: str,
#     docs_dir: Path,
#     asset_dir: Path,
#     downloaded: dict[str, Path],
# ) -> str:
#     """Retorna caminho local absoluto para uma imagem local ou remota."""
#     destination = destination.strip()

#     # Imagens embutidas em data URI são deixadas para o Pandoc.
#     if destination.startswith("data:"):
#         return destination

#     parsed = urllib.parse.urlparse(destination)
#     if parsed.scheme in ("http", "https"):
#         cache_key = destination
#         if cache_key in downloaded:
#             return str(downloaded[cache_key])

#         suffix = Path(urllib.parse.unquote(parsed.path)).suffix
#         if not suffix:
#             suffix = ".img"
#         filename = hashlib.sha256(destination.encode("utf-8")).hexdigest()[:16] + suffix
#         local_path = asset_dir / filename

#         if not local_path.exists():
#             request = urllib.request.Request(
#                 destination,
#                 headers={"User-Agent": "PI1-Toolkit/1.0"},
#             )
#             try:
#                 with urllib.request.urlopen(request, timeout=30) as response:
#                     content = response.read()
#                     content_type = response.headers.get_content_type()
#                 if suffix == ".img":
#                     guessed = mimetypes.guess_extension(content_type)
#                     if guessed:
#                         local_path = asset_dir / (
#                             hashlib.sha256(destination.encode("utf-8")).hexdigest()[:16]
#                             + guessed
#                         )
#                 local_path.write_bytes(content)
#             except (urllib.error.URLError, TimeoutError, OSError) as exc:
#                 raise RuntimeError(
#                     "Não foi possível baixar a imagem remota usada na documentação:\n"
#                     f"  {destination}\n"
#                     "Verifique sua conexão com a internet e se a imagem está pública."
#                 ) from exc

#         downloaded[cache_key] = local_path
#         return str(local_path)

#     # Caminho local: relativo ao arquivo Markdown dentro de docs/.
#     local_source = Path(urllib.parse.unquote(parsed.path))
#     if not local_source.is_absolute():
#         local_source = (docs_dir / local_source).resolve()

#     if not local_source.is_file():
#         raise FileNotFoundError(
#             "Imagem referenciada no Markdown não encontrada:\n"
#             f"  {destination}\n"
#             f"Procurado em: {local_source}"
#         )

#     cache_key = str(local_source)
#     if cache_key in downloaded:
#         return str(downloaded[cache_key])

#     suffix = local_source.suffix or ".img"
#     local_copy = asset_dir / (
#         hashlib.sha256(cache_key.encode("utf-8")).hexdigest()[:16] + suffix
#     )
#     if not local_copy.exists():
#         shutil.copy2(local_source, local_copy)
#     downloaded[cache_key] = local_copy
#     return str(local_copy)


# def prepare_markdown_images(
#     source: Path,
#     docs_dir: Path,
#     asset_dir: Path,
# ) -> Path:
#     """
#     Cria uma cópia temporária do Markdown com imagens em caminhos locais.
#     O arquivo original nunca é modificado.
#     """
#     markdown = source.read_text(encoding="utf-8")
#     markdown = convert_html_images(markdown)
#     downloaded: dict[str, Path] = {}

#     def replace_markdown_image(match: re.Match) -> str:
#         alt = match.group("alt")
#         destination = match.group("destination")
#         title = match.group("title") or ""

#         # Pandoc aceita destinos delimitados por <...>.
#         if destination.startswith("<") and destination.endswith(">"):
#             destination = destination[1:-1]

#         local_destination = _download_or_resolve_image(
#             destination, docs_dir, asset_dir, downloaded
#         )
#         return f"![{alt}](<{local_destination}>){title}"

#     markdown = MARKDOWN_IMAGE_RE.sub(replace_markdown_image, markdown)

#     prepared = asset_dir / "documento_para_pdf.md"
#     prepared.write_text(markdown, encoding="utf-8")
#     return prepared


# # ---------------------------------------------------------------------------
# # Compilação PDF: implementação Python equivalente às receitas do Makefile.
# # ---------------------------------------------------------------------------

# def check_pandoc() -> str:
#     executable = shutil.which("pandoc")
#     if not executable:
#         raise RuntimeError(
#             "Pandoc não foi encontrado no PATH.\n"
#             "No Ubuntu/WSL, instale com:\n"
#             "  sudo apt update && sudo apt install pandoc"
#         )
#     return executable


# def select_documents(identifiers: Iterable[str]) -> list[Document]:
#     requested = list(identifiers)
#     if requested == ["all"]:
#         return DOCUMENTS

#     by_id = {doc.identifier: doc for doc in DOCUMENTS}
#     invalid = [item for item in requested if item not in by_id]
#     if invalid:
#         valid = " ".join(doc.identifier for doc in DOCUMENTS)
#         raise ValueError(
#             f"Identificador(es) inválido(s): {', '.join(invalid)}.\n"
#             f"Identificadores disponíveis: {valid} ou all."
#         )

#     # Preserva a ordem original do Makefile, sem duplicar documentos.
#     selected = set(requested)
#     return [doc for doc in DOCUMENTS if doc.identifier in selected]


# def compile_document(
#     doc: Document,
#     docs_dir: Path,
#     output_dir: Path,
#     info: RepositoryInfo,
#     pandoc: str,
# ) -> Path:
#     source = docs_dir / doc.source
#     if not source.is_file():
#         raise FileNotFoundError(f"Arquivo Markdown não encontrado: {source}")

#     output_dir.mkdir(parents=True, exist_ok=True)
#     output = output_dir / f"{info.prefix}_{doc.suffix}.pdf"

#     # Prepara uma cópia temporária do Markdown. Isso corrige dois casos:
#     # 1) tags HTML <img> (não renderizadas pelo Pandoc para PDF/LaTeX);
#     # 2) imagens remotas (baixadas para arquivos locais antes da compilação).
#     with tempfile.TemporaryDirectory(prefix="pi1_pdf_") as temporary_directory:
#         asset_dir = Path(temporary_directory)
#         prepared_source = prepare_markdown_images(source, docs_dir, asset_dir)

#         command = [
#             pandoc,
#             *PANDOC_BASE_ARGS,
#         ]
#         if doc.landscape:
#             command.extend(["-V", "geometry:landscape"])

#         command.extend([str(prepared_source), "-o", str(output)])

#         print(f"[PDF] {doc.identifier}: {doc.source}")
#         subprocess.run(command, check=True)

#     print(f"      -> {output.relative_to(find_repository_root())}")
#     return output


# def compile_pdfs(
#     identifiers: Iterable[str],
#     docs_dir: Path,
#     output_dir: Path,
#     info: RepositoryInfo,
# ) -> list[Path]:
#     pandoc = check_pandoc()
#     documents = select_documents(identifiers)
#     generated = []

#     for doc in documents:
#         generated.append(
#             compile_document(doc, docs_dir, output_dir, info, pandoc)
#         )

#     print(f"\nConcluído: {len(generated)} PDF(s) gerado(s).")
#     return generated


# def clean_pdfs(output_dir: Path, info: RepositoryInfo) -> int:
#     if not output_dir.exists():
#         print("Não há diretório de saída para limpar.")
#         return 0

#     removed = 0
#     for pdf in output_dir.glob(f"{info.prefix}_*.pdf"):
#         pdf.unlink()
#         print(f"Removido: {pdf.name}")
#         removed += 1

#     print(f"Concluído: {removed} PDF(s) removido(s).")
#     return removed


# # ---------------------------------------------------------------------------
# # Interface de linha de comando.
# # ---------------------------------------------------------------------------

# def build_parser() -> argparse.ArgumentParser:
#     parser = argparse.ArgumentParser(
#         description="Ferramentas locais de documentação do Projeto Integrador 1."
#     )
#     parser.add_argument(
#         "--output-dir",
#         default="docs/build",
#         help="Diretório dos PDFs gerados (padrão: docs/build/).",
#     )

#     subparsers = parser.add_subparsers(dest="command", required=True)

#     pdf_parser = subparsers.add_parser(
#         "pdf", help="Gera PDFs dos documentos Markdown."
#     )
#     pdf_parser.add_argument(
#         "documents",
#         nargs="+",
#         help="Identificadores dos documentos (ex.: 1 4.1 7.5) ou all.",
#     )

#     subparsers.add_parser("clean", help="Remove PDFs gerados para esta equipe.")
#     subparsers.add_parser("info", help="Exibe os dados identificados no nome do repositório.")
#     subparsers.add_parser(
#         "list", help="Lista os documentos e seus identificadores de compilação."
#     )

#     return parser


# def main() -> int:
#     parser = build_parser()
#     args = parser.parse_args()

#     try:
#         root, info, docs_dir = load_context()
#         output_dir = (root / args.output_dir).resolve()

#         if args.command == "info":
#             print(f"Repositório : {info.repository_name}")
#             print(f"Disciplina  : PI1 {info.course_term}")
#             print(f"Professor   : {info.professor}")
#             print(f"Grupo       : {info.group}")
#             print(f"Prefixo PDF : {info.prefix}")
#             print(f"Documentos  : {docs_dir}")
#             print(f"Saída       : {output_dir}")
#             return 0

#         if args.command == "list":
#             for doc in DOCUMENTS:
#                 orientation = "paisagem" if doc.landscape else "retrato"
#                 print(f"{doc.identifier:>4}  {doc.source} [{orientation}]")
#             return 0

#         if args.command == "clean":
#             clean_pdfs(output_dir, info)
#             return 0

#         if args.command == "pdf":
#             compile_pdfs(args.documents, docs_dir, output_dir, info)
#             return 0

#         parser.error("Comando não reconhecido.")

#     except (RuntimeError, ValueError, FileNotFoundError, subprocess.CalledProcessError) as exc:
#         print(f"Erro: {exc}", file=sys.stderr)
#         return 1


# if __name__ == "__main__":
#     raise SystemExit(main())





##################################
# Arquivo Makefile de referência #
##################################

# # Compilação dos documentos Markdown em PDFs.
# # Uso: make 1 PROF=Diogo GRUPO=1
# #      make 4.1 PROF=Diogo GRUPO=1
# #      make all PROF=Diogo GRUPO=1
#
# .DEFAULT_GOAL := help
# PROF ?=
# GRUPO ?=
# PREFIXO = Prof_$(PROF)_Grupo_$(GRUPO)
# PANDOC ?= pandoc
# PANDOC_FLAGS ?= -V geometry:margin=0.8in -V geometry:a4paper
#
# PDFS := $(PREFIXO)_01_TAP.pdf \
#         $(PREFIXO)_02_Requisitos.pdf \
#         $(PREFIXO)_03_EAP.pdf \
#         $(PREFIXO)_04_Estruturas.pdf \
#         $(PREFIXO)_04_Energia.pdf \
#         $(PREFIXO)_04_Hardware.pdf \
#         $(PREFIXO)_04_Software.pdf \
#         $(PREFIXO)_05_Cronograma.pdf \
#         $(PREFIXO)_06_Orcamento.pdf \
#         $(PREFIXO)_07_Estruturas.pdf \
#         $(PREFIXO)_07_Energia.pdf \
#         $(PREFIXO)_07_Hardware.pdf \
#         $(PREFIXO)_07_Software.pdf \
#         $(PREFIXO)_07_Integracao.pdf \
#         $(PREFIXO)_08_Avaliacao_desempenho.pdf \
#         $(PREFIXO)_09_Encerramento.pdf
#
# DOCUMENTOS := 1 2 3 4.1 4.2 4.3 4.4 5 6 7.1 7.2 7.3 7.4 7.5 8 9
#
# .PHONY: all clean help check-pandoc $(DOCUMENTOS)
#
# # Exige PROF e GRUPO somente quando houver solicitação de compilação/limpeza.
# ifneq ($(filter all clean $(DOCUMENTOS),$(MAKECMDGOALS)),)
# ifeq ($(strip $(PROF)),)
# $(error PROF não informado. Use: make 1 PROF=Nome GRUPO=1)
# endif
# ifeq ($(strip $(GRUPO)),)
# $(error GRUPO não informado. Use: make 1 PROF=Nome GRUPO=1)
# endif
# ifeq ($(filter $(GRUPO),1 2),)
# $(error GRUPO deve ser 1 ou 2)
# endif
# endif
#
# check-pandoc:
#     @if ! command -v "$(PANDOC)" >/dev/null 2>&1; then \
#         echo "Erro: Pandoc não está instalado. Instale com: sudo apt update && sudo apt install pandoc"; \
#         exit 1; \
#     fi
#
# all: $(DOCUMENTOS)
#
# # Os alvos numéricos são os identificadores das receitas.
# 1: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) "1 - TAP.md" -o "$(PREFIXO)_01_TAP.pdf"
#
# 2: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) "2 - Requisitos.md" -o "$(PREFIXO)_02_Requisitos.pdf"
#
# 3: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) "3 - EAP.md" -o "$(PREFIXO)_03_EAP.pdf"
#
# 4.1: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) "4.1 - Projeto conceitual de estruturas.md" -o "$(PREFIXO)_04_Estruturas.pdf"
#
# 4.2: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) "4.2 - Projeto conceitual de energia.md" -o "$(PREFIXO)_04_Energia.pdf"
#
# 4.3: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) "4.3 - Projeto conceitual de hardware.md" -o "$(PREFIXO)_04_Hardware.pdf"
#
# 4.4: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) "4.4 - Projeto conceitual de software.md" -o "$(PREFIXO)_04_Software.pdf"
#
# 5: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) -V geometry:landscape "5 - Cronograma.md" -o "$(PREFIXO)_05_Cronograma.pdf"
#
# 6: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) -V geometry:landscape "6 - Orçamento.md" -o "$(PREFIXO)_06_Orcamento.pdf"
#
# 7.1: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) -V geometry:landscape "7.1 - Testes de estrutura.md" -o "$(PREFIXO)_07_Estruturas.pdf"
#
# 7.2: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) -V geometry:landscape "7.2 - Testes de energia.md" -o "$(PREFIXO)_07_Energia.pdf"
#
# 7.3: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) -V geometry:landscape "7.3 - Testes de hardware.md" -o "$(PREFIXO)_07_Hardware.pdf"
#
# 7.4: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) -V geometry:landscape "7.4 - Testes de software.md" -o "$(PREFIXO)_07_Software.pdf"
#
# 7.5: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) -V geometry:landscape "7.5 - Testes de integração.md" -o "$(PREFIXO)_07_Integracao.pdf"
#
# 8: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) -V geometry:landscape "8 - Avaliação de desempenho.md" -o "$(PREFIXO)_08_Avaliacao_desempenho.pdf"
#
# 9: | check-pandoc
#     $(PANDOC) $(PANDOC_FLAGS) "9 - Relatório de encerramento do projeto.md" -o "$(PREFIXO)_09_Encerramento.pdf"
#
# clean:
#     rm -f "$(PREFIXO)"_*.pdf
#
# help:
#     @echo "Uso:"
#     @echo "  make all PROF=Fulano GRUPO=1"
#     @echo "      Gera os 16 PDFs para o professor Fulano, equipe 1"
#     @echo "  make 1 PROF=Fulano GRUPO=1"
#     @echo "      Gera somente o TAP para essa equipe"
#     @echo "  make 4.1 PROF=Fulano GRUPO=1"
#     @echo "      Projeto conceitual de estruturas"
#     @echo "  make 7.5 PROF=Fulano GRUPO=1"
#     @echo "      Testes de integração"
#     @echo "  make clean"
#     @echo "      Remove os PDFs dessa equipe"
#     @echo ""
#     @echo "Parâmetros atuais: PROF=$(PROF), GRUPO=$(GRUPO)"
#     @echo "Prefixo dos arquivos: $(PREFIXO)"
#     @echo ""
#     @echo "PDFs disponíveis para esses parâmetros:"
#     @for pdf in $(PDFS); do echo "  $$pdf"; done
#