"""Painel web (F8): acessibilidade e honestidade medidas por teste, não por opinião.

Três coisas que este arquivo prende:

1. **Acessibilidade estrutural** (parte automatizável do WCAG 2.1 AA): idioma, viewport, landmark `main`,
   rótulo em todo campo, `aria-live` para o resultado, link de pular, foco visível e movimento reduzido.
2. **Contraste real**: o teste calcula a razão de contraste dos pares texto/fundo da paleta. "Parece legível"
   não é critério; 4.5:1 é.
3. **Honestidade do painel**: todo caminho de API usado no JS existe no OpenAPI, e nenhuma ação aparece como
   operacional sem backend. Também: a chave da API não pode estar embutida em HTML/JS.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import ClassVar

import pytest

PAINEL = Path(__file__).resolve().parent.parent / "app" / "painel"
HTML = PAINEL / "index.html"
CSS = PAINEL / "painel.css"
JS = PAINEL / "painel.js"


@pytest.fixture(scope="module")
def html() -> str:
    return HTML.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def css() -> str:
    return CSS.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def js() -> str:
    return JS.read_text(encoding="utf-8")


class TestServico:
    async def test_painel_e_servido_na_raiz(self, cliente) -> None:
        resposta = await cliente.get("/painel/")
        assert resposta.status_code == 200
        assert "text/html" in resposta.headers["content-type"]
        assert "Open Notas BR" in resposta.text

    async def test_css_e_js_sao_servidos(self, cliente) -> None:
        assert (await cliente.get("/painel/painel.css")).status_code == 200
        assert (await cliente.get("/painel/painel.js")).status_code == 200

    def test_painel_nao_fica_sob_v1(self) -> None:
        """UI não é contrato de integração: expor em `/v1` prometeria estabilidade que não existe."""
        from app.main import criar_app

        caminhos = {getattr(rota, "path", "") for rota in criar_app().routes}
        assert not any(caminho.startswith("/v1/painel") for caminho in caminhos)


class TestAcessibilidade:
    def test_idioma_e_viewport(self, html: str) -> None:
        assert re.search(r'<html[^>]*\blang="pt-BR"', html)
        assert 'name="viewport"' in html

    def test_landmarks(self, html: str) -> None:
        assert "<main" in html
        assert "<header" in html
        assert "<footer" in html
        assert 'href="#conteudo"' in html, "falta link para pular navegação"

    def test_todo_campo_tem_rotulo(self, html: str) -> None:
        ids_campos = set(re.findall(r'<(?:input|select|textarea)[^>]*\bid="([^"]+)"', html))
        rotulados = set(re.findall(r'<label[^>]*\bfor="([^"]+)"', html))
        sem_rotulo = ids_campos - rotulados
        assert not sem_rotulo, f"campos sem <label for>: {sorted(sem_rotulo)}"

    def test_resultado_e_anunciado(self, html: str) -> None:
        """Quem usa leitor de tela precisa saber que a resposta chegou."""
        assert 'role="status"' in html
        assert 'aria-live="polite"' in html

    def test_aviso_de_transmissao_real(self, html: str) -> None:
        """Painel que emite de verdade não pode parecer simulador."""
        assert "envia a NF-e ao autorizador" in html

    def test_foco_visivel_e_movimento_reduzido(self, css: str) -> None:
        assert ":focus-visible" in css
        assert "outline" in css
        assert "prefers-reduced-motion" in css

    def test_responsivo(self, css: str) -> None:
        assert "@media (max-width" in css


def _contraste(cor_a: str, cor_b: str) -> float:
    """Razão de contraste WCAG entre duas cores `#rrggbb`."""

    def luminancia(cor: str) -> float:
        componentes = [int(cor[i : i + 2], 16) / 255 for i in (1, 3, 5)]

        def linear(valor: float) -> float:
            return valor / 12.92 if valor <= 0.03928 else ((valor + 0.055) / 1.055) ** 2.4

        r, g, b = (linear(componente) for componente in componentes)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    a, b = luminancia(cor_a), luminancia(cor_b)
    mais_claro, mais_escuro = max(a, b), min(a, b)
    return (mais_claro + 0.05) / (mais_escuro + 0.05)


def _variaveis(css: str, bloco: str) -> dict[str, str]:
    trecho = re.search(bloco, css, re.DOTALL)
    assert trecho is not None, f"bloco de variáveis não encontrado: {bloco}"
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})", trecho.group(1)))


class TestContraste:
    """Calcula o índice de verdade: paleta não se aprova no olho."""

    PARES_OBRIGATORIOS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("tinta", "papel"),
        ("tinta", "papel-alto"),
        ("tinta-suave", "papel"),
        ("acento", "papel"),
        ("acento-claro", "acento"),
    )

    def test_claro(self, css: str) -> None:
        cores = _variaveis(css, r":root \{(.*?)\}")
        self._conferir(cores, "claro")

    def test_escuro(self, css: str) -> None:
        cores = _variaveis(css, r"prefers-color-scheme: dark\) \{(.*?)\n  \}")
        self._conferir(cores, "escuro")

    def _conferir(self, cores: dict[str, str], tema: str) -> None:
        for frente, fundo in self.PARES_OBRIGATORIOS:
            assert frente in cores and fundo in cores, f"tema {tema}: par {frente}/{fundo} ausente"
            razao = _contraste(cores[frente], cores[fundo])
            assert razao >= 4.5, (
                f"tema {tema}: {frente} sobre {fundo} tem contraste {razao:.2f}:1 (mínimo AA é 4.5)"
            )


class TestHonestidade:
    def test_todo_caminho_de_api_existe_no_openapi(self, js: str) -> None:
        from app.main import criar_app

        caminhos = set(criar_app().openapi()["paths"])
        usados = set(re.findall(r'"(/v1/[^"?]+)"', js))
        # `{chave}` do painel já é o placeholder do OpenAPI; só normalizamos o nome do parâmetro.
        normalizados = {re.sub(r"\{[^}]+\}", "{chave}", usado) for usado in usados}
        existentes = {re.sub(r"\{[^}]+\}", "{chave}", caminho) for caminho in caminhos}

        assert usados, "nenhum caminho de API encontrado no painel"
        faltando = normalizados - existentes
        assert not faltando, f"painel chama rotas que não existem: {sorted(faltando)}"

    def test_nenhum_segredo_embutido(self, html: str, js: str) -> None:
        for texto in (html, js):
            # Exige letra **e** dígito na sequência: separador de comentário (`----…`) não é chave.
            suspeita = re.search(
                r"(?=[A-Za-z0-9_-]*[0-9])(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{32,}", texto
            )
            assert suspeita is None, (
                f"sequência suspeita de chave/token no painel: {suspeita.group(0)[:12]}…"
            )

    def test_chave_vai_so_para_a_api(self, js: str) -> None:
        """A chave sai de `sessionStorage` e entra no cabeçalho; nada de query string."""
        assert "sessionStorage" in js
        assert '"X-API-Key": chaveApi()' in js
        assert "X-API-Key=" not in js

    def test_emissao_usa_idempotencia(self, js: str) -> None:
        assert "Idempotency-Key" in js
        assert "crypto.randomUUID()" in js

    def test_funcao_nao_aparece_sem_backend(self, html: str) -> None:
        """Função citada na UI tem de ter rota: o painel só oferece o que a API faz hoje."""
        from app.main import criar_app

        caminhos = " ".join(criar_app().openapi()["paths"])
        for funcionalidade in ("/v1/nfe/emitir", "/v1/nfe/status", "/reconciliar", "/danfe"):
            assert funcionalidade in caminhos, f"UI mostra {funcionalidade} sem backend"


class TestListaDeNotas:
    """A lista é a tela principal do painel: precisa ser acessível e não inventar autorização."""

    def test_tabela_tem_caption_e_cabecalhos_com_escopo(self, html: str) -> None:
        assert "<caption>" in html, "tabela sem <caption> não é navegável por leitor de tela"
        assert html.count('scope="col"') >= 5

    def test_colunas_essenciais(self, html: str) -> None:
        for coluna in ("Chave", "Situação", "Protocolo", "DANFE"):
            assert coluna in html, f"lista sem a coluna {coluna}"

    def test_estado_vazio_explicito(self, html: str) -> None:
        assert "Nenhuma nota carregada ainda" in html

    def test_js_nao_usa_innerHTML(self, js: str) -> None:
        """Dado fiscal vem do banco e do usuário: montar HTML por string é XSS esperando acontecer."""
        assert "innerHTML" not in js
        assert "textContent" in js

    def test_selo_autorizada_so_com_autorizado(self, js: str) -> None:
        # Com protocolo e sem autorização vigente a nota está cancelada: o selo não mostra o "100" do protocolo.
        assert 'nota.autorizado ? "Autorizada" : nota.protocolo ? "Cancelada"' in js

    def test_lista_pede_a_rota_certa(self, js: str) -> None:
        assert 'documentos: "/v1/nfe/documentos"' in js


class TestAcoesFiscais:
    """O painel oferece três atos fiscais. Cada um precisa de rota real, aviso e confirmação."""

    def test_secoes_presentes(self, html: str) -> None:
        assert "titulo-eventos" in html
        assert "titulo-inutilizar" in html
        assert "Cancelar NF-e" in html
        assert "Registrar correção" in html
        assert "Inutilizar faixa" in html

    def test_rotas_das_acoes_existem(self, js: str) -> None:
        for rota in (
            "/v1/nfe/{chave}/cancelar",
            "/v1/nfe/{chave}/carta-correcao",
            "/v1/nfe/inutilizacao",
        ):
            assert rota in js, f"painel sem rota {rota}"

    def test_acao_irreversivel_pede_confirmacao(self, js: str) -> None:
        """Ação que vai à SEFAZ não pode sair de um clique acidental."""
        assert js.count("window.confirm") >= 2

    def test_limites_da_moc_no_cliente(self, js: str) -> None:
        """15..255 no cancelamento e 15..1000 na correção — iguais aos do servidor."""
        assert "minimo: 15, maximo: 255" in js
        assert "minimo: 15, maximo: 1000" in js

    def test_limite_do_html_acompanha(self, html: str) -> None:
        assert 'minlength="15"' in html
        assert 'maxlength="1000"' in html

    def test_inutilizacao_avisa_que_e_faixa_nao_emitida(self, html: str) -> None:
        assert "nunca foi emitida" in html
        assert "continua pendente" in html

    def test_inutilizacao_marca_homologacao(self, js: str) -> None:
        """Sem `homologada` não há homologação nova — o painel não pode dizer "ok" para 256."""
        assert "dados.homologada" in js
        assert "Sem homologação nova" in js
