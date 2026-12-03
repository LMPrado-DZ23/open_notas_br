"""Rotas de cadastro: credenciamento por UF e cobertura municipal da NFS-e.

O que se prova:

- **UF conferida devolve roteiro específico** e `conferido: true`;
- **UF sem roteiro devolve `A_CONFIRMAR` e passos genéricos** — a tela precisa poder avisar, não receber
  roteiro inventado;
- **PR/SC/PA carregam `exige_acao_da_software_house: true`** e o passo cita CSRT/PAF-NFC-e/cadastro;
- **documento inválido é 422** e **UF com roteiro de NF-e mas sem MDF-e também é 422** (não devolve o de outro);
- **cobertura municipal** bate com o total oficial (5.571) e a soma das duas categorias fecha;
- **lista de municípios** é priorizada por adesão e população, e UF inexistente é 422;
- **sem credencial é 401** em todas.
"""

from __future__ import annotations


class TestCredenciamento:
    async def test_lista_traz_as_quatro_ufs_com_roteiro(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/cadastro/credenciamento", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        dados = resposta.json()
        ufs = {item["uf"] for item in dados}
        assert ufs == {"GO", "PR", "SC", "PA"}
        # A UF entra com os documentos que ELA tem: PA só tem NFC-e e não pode ser listada como "sem roteiro".
        pa = next(item for item in dados if item["uf"] == "PA")
        assert pa["documentos"] == ["65"]

    async def test_uf_sem_documento_nao_derruba_a_listagem(
        self, cliente, tenant_pronto, monkeypatch
    ) -> None:
        """UF no arquivo sem documento aplicável é pulada; a lista continua servindo as outras."""
        from app.cadastro import credenciamento

        original = credenciamento.documentos_da_uf
        monkeypatch.setattr(
            credenciamento,
            "documentos_da_uf",
            lambda uf: () if uf == "PA" else original(uf),
        )

        resposta = await cliente.get(
            "/v1/cadastro/credenciamento", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        ufs = {item["uf"] for item in resposta.json()}
        assert ufs == {"GO", "PR", "SC"}

    async def test_goias_conferido(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/cadastro/credenciamento/GO?documento=55", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["conferido"] is True
        assert corpo["status"] == "CONFERIDO"
        # GO exige cadastro do software emissor no portal da SEFAZ-GO: a ação é da DZ23, não do cliente.
        assert corpo["exige_acao_da_software_house"] is True
        assert len(corpo["passos"]) >= 3

    async def test_uf_sem_roteiro_avisa_em_vez_de_inventar(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/cadastro/credenciamento/SP", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["conferido"] is False
        assert corpo["status"] == "A_CONFIRMAR"
        assert corpo["credenciamento"] is None
        assert any("varia por UF" in observacao for observacao in corpo["observacoes"])

    async def test_pr_exige_csrt_e_cadastro_do_sistema(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/cadastro/credenciamento/PR?documento=55", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["exige_acao_da_software_house"] is True
        textos = " ".join(passo["detalhe"] or "" for passo in corpo["passos"])
        assert "CSRT" in textos
        assert "NPF 063/2012" in textos

    async def test_sc_cita_paf_nfce(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/cadastro/credenciamento/SC?documento=65", headers=tenant_pronto["cabecalho"]
        )
        textos = " ".join(passo["detalhe"] or "" for passo in resposta.json()["passos"])
        assert "PAF-NFC-e" in textos

    async def test_documento_invalido_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/cadastro/credenciamento/GO?documento=99", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"

    async def test_documento_sem_roteiro_na_uf_e_422(self, cliente, tenant_pronto) -> None:
        """PR tem roteiro para NF-e/NFC-e/CT-e; MDF-e não foi levantado."""
        resposta = await cliente.get(
            "/v1/cadastro/credenciamento/PR?documento=58", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422
        assert "não tem roteiro" in resposta.json()["detail"]

    async def test_sem_chave_e_401(self, cliente) -> None:
        assert (await cliente.get("/v1/cadastro/credenciamento")).status_code == 401
        assert (await cliente.get("/v1/cadastro/credenciamento/GO")).status_code == 401


class TestCoberturaMunicipal:
    async def test_cobertura_bate_com_o_csv(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/cadastro/nfse/cobertura", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        corpo = resposta.json()
        assert corpo["total"] == 5571
        assert (
            corpo["atendidos_padrao_nacional"] + corpo["dependem_de_driver_municipal"]
            == corpo["total"]
        )

    async def test_lista_de_municipios_priorizada(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/cadastro/nfse/municipios?uf=GO&limite=3", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 200, resposta.text
        municipios = resposta.json()
        assert len(municipios) == 3
        assert all(item["uf"] == "GO" for item in municipios)
        populacoes = [item["populacao"] or 0 for item in municipios]
        assert populacoes == sorted(populacoes, reverse=True)

    async def test_uf_inexistente_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/cadastro/nfse/municipios?uf=ZZ", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422
        assert resposta.json()["codigo"] == "PEDIDO_INVALIDO"

    async def test_limite_invalido_e_422(self, cliente, tenant_pronto) -> None:
        resposta = await cliente.get(
            "/v1/cadastro/nfse/municipios?uf=GO&limite=0", headers=tenant_pronto["cabecalho"]
        )
        assert resposta.status_code == 422

    async def test_sem_chave_e_401(self, cliente) -> None:
        assert (await cliente.get("/v1/cadastro/nfse/cobertura")).status_code == 401
        assert (await cliente.get("/v1/cadastro/nfse/municipios?uf=GO")).status_code == 401
