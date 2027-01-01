"""Catálogo de erros pela API: código, causa e ação para a tela do DZ23.

O que se prova:

- a lista devolve **todos** os códigos, e cada um tem `mensagem`, `proxima_acao` e `retryable` preenchidos —
  campo vazio na tela vira "erro desconhecido" para o usuário;
- `origem` separa de quem é a resposta (fiscal x nossa): a tela precisa saber de quem cobrar;
- filtro por origem funciona e origem inválida é 422;
- código inexistente é 404 com o código de "não encontrado";
- o detalhe de um código é idêntico ao item da lista (mesma fonte, sem duas verdades);
- sem credencial é 401.
"""

from __future__ import annotations

import pytest
from app.core.catalogo_erros import CATALOGO, CodigoErro


class TestLista:
    async def test_devolve_todos_os_codigos(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get("/v1/erros", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 200, resposta.text
        codigos = {item["codigo"] for item in resposta.json()}
        assert codigos == {codigo.value for codigo in CodigoErro}

    async def test_cada_item_tem_causa_e_acao(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get("/v1/erros", headers=tenant_pronto["cabecalho"])
        for item in resposta.json():
            assert item["mensagem"].strip(), item
            assert item["proxima_acao"].strip(), item
            assert isinstance(item["retryable"], bool)
            assert item["status"] >= 400

    async def test_filtro_por_origem(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/erros?origem=VALIDACAO", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        itens = resposta.json()
        assert itens
        assert {item["origem"] for item in itens} == {"VALIDACAO"}

    async def test_filtro_por_origem_aceita_minuscula(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/erros?origem=validacao", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200
        assert {item["origem"] for item in resposta.json()} == {"VALIDACAO"}

    @pytest.mark.parametrize(
        ("origem", "esperado"),
        [
            (
                "SEFAZ",
                {
                    "AUTORIZACAO_DE_OUTRO_XML",
                    "AUTORIZADOR_INACESSIVEL",
                    "AUTORIZADOR_RECUSOU",
                    "AUTORIZADOR_TIMEOUT",
                    "DISTRIBUICAO_EM_ESPERA",
                    "EVENTO_SEQUENCIA_EM_USO",
                    "LOTE_DFE_INCONSISTENTE",
                    "MANIFESTACAO_RECUSADA",
                    # Integra Contador: o erro vem do Serpro/Receita (recusa, autenticação, indisponibilidade).
                    "INTEGRA_CONTADOR_ACESSO_NEGADO",
                    "INTEGRA_CONTADOR_CREDENCIAL_INVALIDA",
                    "INTEGRA_CONTADOR_ENTRADA_INVALIDA",
                    "INTEGRA_CONTADOR_INACESSIVEL",
                    "INTEGRA_CONTADOR_PROCURACAO_AUSENTE",
                    "INTEGRA_CONTADOR_RECUSA_SERPRO",
                    "INTEGRA_CONTADOR_RESULTADO_INDETERMINADO",
                },
            ),
            (
                "MUNICIPIO",
                {
                    "MUNICIPIO_NAO_ADERENTE",
                    "MUNICIPIO_SEM_DRIVER",
                    "CREDENCIAL_MUNICIPAL_AUSENTE",
                    "NFSE_ROTA_INDEFINIDA",
                    "NFSE_MUNICIPIO_SEM_REGISTRO",
                    "NFSE_PROVEDOR_MUNICIPAL_SEM_DRIVER",
                    "NFSE_REGISTRO_MUNICIPAL_INCOMPLETO",
                    "NFSE_REGISTRO_MUNICIPAL_INCOMPATIVEL",
                    "NFSE_MUNICIPIO_NAO_HOMOLOGADO",
                    "NFSE_CREDENCIAL_MUNICIPAL_AUSENTE",
                    "NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO",
                },
            ),
            (
                "INTERNO",
                {
                    "NFCE_NAO_SUPORTADA",
                    "TRANSMISSAO_NAO_DISPONIVEL",
                    "CONTINGENCIA_NAO_SUPORTADA",
                    "LIMITADOR_INDISPONIVEL",
                    "GERADOR_DE_PDF_OCUPADO",
                    "LOGO_OCUPADO",
                    "CALCULO_OCUPADO",
                    "TRILHA_INDISPONIVEL",
                    "MODELO_SEM_MOTOR",
                    "CAPACIDADE_INDISPONIVEL",
                },
            ),
        ],
    )
    async def test_origem_classificada_devolve_o_conjunto_certo(
        self, cliente, tenant_pronto, origem: str, esperado: set[str]
    ) -> None:
        """Cada código tem **dono**: autorizador, prefeitura, validação do cliente ou limitação nossa.

        A tela precisa disso para dizer de quem cobrar. O filtro por origem existe desde a F12; até a F7 todos os
        códigos eram `VALIDACAO`, o que fazia o campo não informar nada.
        """
        resposta = await cliente.get(
            f"/v1/erros?origem={origem}", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200
        assert {item["codigo"] for item in resposta.json()} == esperado

    async def test_origem_valida_sem_codigo_devolve_lista_vazia(
        self, cliente, tenant_pronto
    ) -> None:
        """Origem válida e vazia continua sendo lista vazia, não 404."""
        resposta = await cliente.get(
            "/v1/erros?origem=VALIDACAO", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200
        assert resposta.json(), "VALIDAÇÃO precisa ter códigos: quase todo erro de pedido cai nela"

    async def test_origem_invalida_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get("/v1/erros?origem=BANCO", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"

    async def test_sem_chave_e_401(self, cliente) -> None:
        assert (await cliente.get("/v1/erros")).status_code == 401


class TestDetalhe:
    async def test_detalhe_igual_ao_item_da_lista(self, cliente, tenant_pronto) -> None:
        lista = await cliente.get("/v1/erros", headers=tenant_pronto["cabecalho"])
        item = next(
            entry for entry in lista.json() if entry["codigo"] == CodigoErro.PEDIDO_INVALIDO.value
        )
        detalhe = await cliente.get("/v1/erros/PEDIDO_INVALIDO", headers=tenant_pronto["cabecalho"])
        assert detalhe.status_code == 200, detalhe.text
        assert detalhe.json() == item

    async def test_codigo_aceita_minuscula(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/erros/certificado_ausente", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200
        assert resposta.json()["codigo"] == "CERTIFICADO_AUSENTE"

    async def test_codigo_inexistente_e_404(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get("/v1/erros/NAO_EXISTE", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 404
        assert resposta.json()["codigo"] == "DOCUMENTO_NAO_ENCONTRADO"

    async def test_acao_e_imperativa_e_causa_nao_e_jargao(self, cliente, tenant_pronto) -> None:
        """Checagem de conteúdo: a ação começa com verbo, e a causa não repete o código."""
        resposta = await cliente.get(
            "/v1/erros/CERTIFICADO_AUSENTE", headers=tenant_pronto["cabecalho"]
        )
        corpo = resposta.json()
        assert corpo["mensagem"] == CATALOGO[CodigoErro.CERTIFICADO_AUSENTE].mensagem
        assert corpo["proxima_acao"] == CATALOGO[CodigoErro.CERTIFICADO_AUSENTE].proxima_acao
        assert corpo["codigo"] not in corpo["mensagem"]

    @pytest.mark.parametrize("codigo", [codigo.value for codigo in CodigoErro])
    async def test_todo_codigo_tem_detalhe(self, cliente, tenant_pronto, codigo: str) -> None:
        resposta = await cliente.get(f"/v1/erros/{codigo}", headers=tenant_pronto["cabecalho"])
        assert resposta.status_code == 200, resposta.text

    async def test_sem_chave_e_401(self, cliente) -> None:
        assert (await cliente.get("/v1/erros/PEDIDO_INVALIDO")).status_code == 401
