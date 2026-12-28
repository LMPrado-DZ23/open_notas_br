"""Emissão de NF-e contra transporte falso com respostas reais do leiaute.

O que se prova aqui é o contrato que a SEFAZ impõe, não conectividade:

- `cStat 100` → autorizada, **com protocolo** e `procNFe` (NFe + protNFe) persistidos;
- `cStat 204`/`539` (duplicidade) → não autorizada, com motivo, sem `procNFe`;
- `cStat 105` (lote em processamento) → recibo guardado, documento em processamento;
- rejeição (225) → não autorizada, motivo do leiaute;
- timeout no envio → documento fica `PROCESSANDO` com `SEM_CONFIRMACAO` (reconciliação consulta antes de
  reenviar) e a exceção sobe — nunca "autorizada" sem protocolo (A5).

As respostas são envelopes SOAP com `retEnviNFe` no namespace da NF-e, no formato que o leiaute define.
"""

from __future__ import annotations

import uuid

import pytest
from app.db.models.enums import AmbienteFiscal, TipoDocumento
from app.db.models.invoice import FiscalDocument
from app.db.models.tenant import Tenant
from app.nfe import numeracao
from app.nfe.servico import emitir
from app.nfe.transporte import ErroTransporte
from lxml import etree
from sqlalchemy import select

from tests.nfe_comum import ITEM_DECLARADO, NOTA_DECLARADA
from tests.test_fase2_certificado import SENHA, gerar_pfx
from tests.test_numeracao_nfe import CNPJ

NS_NFE = "http://www.portalfiscal.inf.br/nfe"

PEDIDO = {
    "emitente": {
        "cnpj": "11222333000181",
        "nome": "Emitente Teste",
        "ie": "1234567890",
        "crt": "3",
        "logradouro": "Rua A",
        "numero": "1",
        "bairro": "Centro",
        "municipio": "Goiania",
        "codigo_municipio": "5208707",
        "uf": "GO",
        "cep": "74000000",
    },
    "destinatario": {
        "documento": "11144477735",
        "indicador_ie": "9",
        "nome": "Consumidor Teste",
        "logradouro": "Rua B",
        "numero": "2",
        "bairro": "Centro",
        "municipio": "Goiania",
        "codigo_municipio": "5208707",
        "uf": "GO",
        "cep": "74000000",
    },
    **NOTA_DECLARADA,
    "itens": [
        {
            **ITEM_DECLARADO,
            "descricao": "Produto",
            "ncm": "22030000",
            "cfop": "5102",
            "unidade": "UN",
            "quantidade": "1",
            "valor_unitario": "10.00",
        }
    ],
}

URL = "https://homologacao.sefaz.invalida/nfe/ws"


def _pedido():
    from app.nfe.pedido import PedidoNfeIn

    return PedidoNfeIn.model_validate(PEDIDO)


@pytest.fixture
def certificado():
    from app.certificates.cofre import CertificadoA1

    return CertificadoA1.de_pfx(gerar_pfx(), SENHA.decode())


class TransporteFalso:
    """Devolve um envelope SOAP pronto e registra o corpo enviado."""

    def __init__(self, corpo_resposta: bytes) -> None:
        self._resposta = corpo_resposta
        self.enviados: list[bytes] = []

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.enviados.append(corpo)
        return self._resposta


class TransporteQueDemora:
    """Simula timeout **depois** de o pedido sair: o pior caso para duplicidade."""

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        raise TimeoutError("sem resposta do autorizador")


class TransporteDerivaChave(TransporteFalso):
    """Monta a resposta a partir da chave da emissão recebida, sem sondar outra nota."""

    def __init__(self, montar_resposta) -> None:
        super().__init__(b"")
        self._montar = montar_resposta

    async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
        self.enviados.append(corpo)
        inf = etree.fromstring(corpo).find(f".//{{{NS_NFE}}}infNFe")
        assert inf is not None
        return self._montar(inf.attrib["Id"][3:])


def _retorno(conteudo: str) -> bytes:
    return (
        b'<?xml version="1.0" encoding="utf-8"?>'
        b'<soap:Envelope xmlns:soap="http://www.w3.org/2003/05/soap-envelope">'
        b"<soap:Body>"
        + f'<retEnviNFe xmlns="{NS_NFE}" versao="4.00">{conteudo}</retEnviNFe>'.encode()
        + b"</soap:Body></soap:Envelope>"
    )


def _autorizada(chave: str) -> bytes:
    return _retorno(
        "<cStat>100</cStat><xMotivo>Autorizado o uso da NF-e</xMotivo>"
        f'<protNFe versao="4.00"><infProt><tpAmb>2</tpAmb><chNFe>{chave}</chNFe>'
        "<nProt>135260000000001</nProt><cStat>100</cStat>"
        "<xMotivo>Autorizado o uso da NF-e</xMotivo></infProt></protNFe>"
    )


async def _tenant(sessao) -> uuid.UUID:
    slug = f"nfe-emit-{uuid.uuid4().hex[:8]}"
    tenant = Tenant(
        slug=slug,
        nome=f"Tenant {slug}",
        api_key_prefix=slug[:8],
        api_key_hash=f"hash-{slug}"[:16].ljust(16, "0"),
    )
    sessao.add(tenant)
    await sessao.flush()
    await sessao.commit()
    return tenant.id


async def _emitir(sessao, tenant_id, certificado, transporte, **kwargs):
    return await emitir(
        sessao,
        tenant_id=tenant_id,
        pedido=_pedido(),
        certificado=certificado,
        transporte=transporte,
        url=URL,
        **{"ambiente": AmbienteFiscal.HOMOLOGACAO, **kwargs},
    )


class TestAutorizacao:
    async def test_cstat_100_persiste_protocolo_e_procnfe(self, sessao_db, certificado) -> None:
        tenant_id = await _tenant(sessao_db)

        transporte = TransporteDerivaChave(_autorizada)
        resultado = await _emitir(sessao_db, tenant_id, certificado, transporte, serie=1)
        await sessao_db.commit()

        assert resultado.autorizada is True
        assert resultado.cstat == "100"
        assert resultado.protocolo == "135260000000001"
        assert resultado.xml_autorizado is not None
        assert b"protNFe" in resultado.xml_autorizado
        assert b"nfeProc" in resultado.xml_autorizado

        documento = await sessao_db.scalar(
            select(FiscalDocument).where(FiscalDocument.id == resultado.documento_id)
        )
        assert documento is not None
        assert documento.tipo_documento is TipoDocumento.NFE
        assert documento.protocolo == "135260000000001"
        assert documento.codigo_status == "100"
        assert documento.chave == resultado.chave
        assert len(documento.chave or "") == 44

    async def test_numero_avanca_na_numeracao(self, sessao_db, certificado) -> None:
        tenant_id = await _tenant(sessao_db)
        primeiro = await _emitir(
            sessao_db, tenant_id, certificado, TransporteFalso(_retorno("<cStat>999</cStat>"))
        )
        segundo = await _emitir(
            sessao_db, tenant_id, certificado, TransporteFalso(_retorno("<cStat>999</cStat>"))
        )
        await sessao_db.commit()

        assert (primeiro.numero, segundo.numero) == (1, 2)
        assert await numeracao.proximo(sessao_db, tenant_id, emitente=CNPJ, ambiente="2") == 3


class TestRecusasDoLeiaute:
    @pytest.mark.parametrize(
        ("cstat", "motivo"),
        [
            ("204", "Duplicidade de NF-e"),
            ("539", "Duplicidade de NF-e com diferenca na chave de acesso"),
            ("225", " Falha no Schema XML do lote"),
        ],
    )
    async def test_recusa_nao_autoriza_e_guarda_motivo(
        self, sessao_db, certificado, cstat: str, motivo: str
    ) -> None:
        tenant_id = await _tenant(sessao_db)
        transporte = TransporteFalso(_retorno(f"<cStat>{cstat}</cStat><xMotivo>{motivo}</xMotivo>"))

        resultado = await _emitir(sessao_db, tenant_id, certificado, transporte)
        await sessao_db.commit()

        assert resultado.autorizada is False
        assert resultado.cstat == cstat
        assert resultado.motivo == motivo
        assert resultado.xml_autorizado is None
        assert resultado.protocolo is None

        documento = await sessao_db.scalar(
            select(FiscalDocument).where(FiscalDocument.id == resultado.documento_id)
        )
        assert documento is not None
        assert documento.codigo_status == cstat
        assert documento.xml_autorizado is None, "não se persiste procNFe de nota recusada"

    async def test_cstat_105_guarda_recibo_e_nao_autoriza(self, sessao_db, certificado) -> None:
        tenant_id = await _tenant(sessao_db)
        transporte = TransporteFalso(
            _retorno(
                "<cStat>105</cStat><xMotivo>Lote em processamento</xMotivo>"
                "<infRec><nRec>521000000000001</nRec></infRec>"
            )
        )

        resultado = await _emitir(sessao_db, tenant_id, certificado, transporte)
        await sessao_db.commit()

        assert resultado.autorizada is False
        assert resultado.recibo == "521000000000001"
        assert resultado.protocolo is None


class TestTimeout:
    async def test_timeout_deixa_documento_sem_confirmacao(self, sessao_db, certificado) -> None:
        """Reenviar sem consultar a situação é como se cria duplicidade (204/539)."""
        tenant_id = await _tenant(sessao_db)

        with pytest.raises(ErroTransporte):
            await _emitir(sessao_db, tenant_id, certificado, TransporteQueDemora())
        await sessao_db.commit()

        documento = await sessao_db.scalar(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == tenant_id,
                FiscalDocument.tipo_documento == TipoDocumento.NFE,
            )
        )
        assert documento is not None
        assert documento.codigo_status == "SEM_CONF"
        assert documento.protocolo is None
        assert documento.xml_autorizado is None

    async def test_falha_de_transporte_generica_nao_vira_autorizacao(
        self, sessao_db, certificado
    ) -> None:
        class TransporteQuebrado:
            async def enviar(self, *, url: str, corpo: bytes, timeout_s: float) -> bytes:
                raise ConnectionError("conexão recusada")

        tenant_id = await _tenant(sessao_db)
        with pytest.raises(ErroTransporte):
            await _emitir(sessao_db, tenant_id, certificado, TransporteQuebrado())
        await sessao_db.commit()

        documento = await sessao_db.scalar(
            select(FiscalDocument).where(
                FiscalDocument.tenant_id == tenant_id,
                FiscalDocument.tipo_documento == TipoDocumento.NFE,
            )
        )
        assert documento is not None
        assert documento.codigo_status == "SEM_CONF"


class TestValidacaoAntesDeEnviar:
    async def test_xml_invalido_nao_chega_ao_autorizador(
        self, sessao_db, certificado, monkeypatch
    ) -> None:
        """Rejeição de leiaute é erro nosso; cada uma custaria numeração."""
        from app.nfe import servico

        def explodir(_xml: bytes, **_kwargs: object) -> None:
            from app.nfe.validacao import ErroValidacaoNFe

            raise ErroValidacaoNFe("XML não valida no XSD 4.00: simulado")

        monkeypatch.setattr(servico, "validar_xsd", explodir)
        transporte = TransporteFalso(_retorno("<cStat>100</cStat>"))
        tenant_id = await _tenant(sessao_db)

        with pytest.raises(Exception, match="não valida"):
            await _emitir(sessao_db, tenant_id, certificado, transporte)
        assert transporte.enviados == [], "nada pode ser enviado antes de validar"


def test_envelope_enviado_tem_a_nota_assinada() -> None:
    """O corpo do envio é `enviNFe` com a NFe assinada, não a nota solta."""
    from app.nfe.lote import montar_enviNFe

    envelope = montar_enviNFe([b"<NFe/>"], id_lote="1", sincrono=True)
    raiz = etree.fromstring(envelope)
    assert raiz.tag == f"{{{NS_NFE}}}enviNFe"
    assert raiz.find(f".//{{{NS_NFE}}}NFe") is not None


class TestProcnfeAusente:
    async def test_cstat_100_sem_protNFe_nao_inventa_xml_de_distribuicao(
        self, sessao_db, certificado
    ) -> None:
        """Resposta diz "autorizada" mas não traz protocolo: não se fabrica `procNFe`."""
        tenant_id = await _tenant(sessao_db)
        transporte = TransporteFalso(
            _retorno("<cStat>100</cStat><xMotivo>Autorizado o uso da NF-e</xMotivo>")
        )

        resultado = await _emitir(sessao_db, tenant_id, certificado, transporte)
        await sessao_db.commit()

        assert resultado.autorizada is False
        assert resultado.protocolo is None
        assert resultado.xml_autorizado is None, "sem protNFe não existe XML de distribuição"


class TestProvaDeAutorizacao:
    @pytest.mark.parametrize("nprot", [b"", b"<nProt></nProt>", b"<nProt>   </nProt>"])
    async def test_nprot_ausente_vazio_ou_branco_nao_autoriza(
        self, sessao_db, certificado, nprot
    ) -> None:
        tenant_id = await _tenant(sessao_db)
        transporte = TransporteDerivaChave(
            lambda chave: _autorizada(chave).replace(b"<nProt>135260000000001</nProt>", nprot)
        )
        resultado = await _emitir(sessao_db, tenant_id, certificado, transporte)
        await sessao_db.commit()
        sessao_db.expire_all()
        documento = await sessao_db.get(FiscalDocument, resultado.documento_id)
        assert documento is not None
        assert resultado.autorizada is False
        assert resultado.cstat == "100"
        assert resultado.protocolo is documento.protocolo is None
        assert resultado.xml_autorizado is documento.xml_autorizado is None


class TestValidacaoXsd:
    def test_schema_ausente_falha_alto(self, tmp_path) -> None:
        """Sem schema não há validação: recusar é obrigatório, nunca 'passou porque não achei'."""
        from app.nfe.validacao import ErroValidacaoNFe, validar_xsd

        with pytest.raises(ErroValidacaoNFe, match="schema de NF-e não encontrado"):
            validar_xsd(b"<NFe/>", schemas_dir=tmp_path)

    def test_xml_malformado_vira_erro_de_validacao(self) -> None:
        from app.nfe.validacao import ErroValidacaoNFe, validar_xsd

        with pytest.raises(ErroValidacaoNFe, match="mal formado"):
            validar_xsd(b"<NFe><infNFe", schemas_dir=None) if False else validar_xsd(
                b"<NFe><infNFe"
            )

    def test_xml_fora_do_leiaute_e_recusado(self) -> None:
        from app.nfe.validacao import ErroValidacaoNFe, validar_xsd

        with pytest.raises(ErroValidacaoNFe, match="não valida no XSD"):
            validar_xsd(b'<NFe xmlns="http://www.portalfiscal.inf.br/nfe"/>')


class TestValorTotal:
    async def test_soma_dos_itens_em_decimal(self, sessao_db, certificado) -> None:
        from app.nfe.pedido import montar_nota
        from app.nfe.servico import valor_total

        nota = montar_nota(_pedido())
        assert str(valor_total(nota)) == "10.00"
