"""Os três DF-e de serviços do núcleo comum (NFCom, NFAg e NFGás) lado a lado, para os testes que provam um
comportamento do núcleo pela rota de cada documento (`@pytest.mark.parametrize` sobre `DOCUMENTOS`)."""

from __future__ import annotations

import base64
import uuid
from dataclasses import dataclass
from types import ModuleType
from typing import Any

from app.dfe_servicos import Perfil
from app.dfe_servicos import evento as nucleo_evento
from app.nfag.perfil import PERFIL as PERFIL_NFAG
from app.nfcom.perfil import PERFIL as PERFIL_NFCOM
from app.nfe.soap import desenvelopar
from app.nfgas.perfil import PERFIL as PERFIL_NFGAS

from tests import nfag_comum, nfcom_comum, nfgas_comum


@dataclass(frozen=True)
class Doc:
    perfil: Perfil
    comum: ModuleType
    #: Rota v1 do status do serviço (a da NFCom veio antes do núcleo e ficou com o nome dela).
    rota_status: str

    @property
    def slug(self) -> str:
        return self.perfil.slug

    @property
    def ns(self) -> str:
        return self.perfil.ns

    async def tenant(self, cliente, sessao_db) -> dict:
        dados = await getattr(self.comum, f"tenant_{self.slug}")(cliente, sessao_db)
        await self.comum.cadastrar_endpoints(sessao_db)
        return dados

    def ret_autorizacao(self, chave: str, **extra: Any) -> bytes:
        return getattr(self.comum, f"ret_{self.slug}")(chave, **extra)

    def autoriza(self, corpo: bytes) -> bytes:
        return self.ret_autorizacao(self.comum.chave_do_envio(corpo))

    def ret_status(self, **extra: Any) -> bytes:
        if self.slug == "nfcom":
            return self.comum.ret_cons_stat_serv(**extra)
        return self.comum.ret_status(**extra)

    def corpo_v1(self, **emitente: Any) -> dict:
        return {
            "serie": 1,
            "emitente": self.comum.emitente(**emitente),
            "documento": self.comum.documento(),
        }

    def pedido_v2(self, **extra: Any) -> dict:
        corpo = {
            "referencia": uuid.uuid4().hex,
            "ambiente": "simulacao",
            "calculo": {
                "id": str(uuid.uuid4()),
                "motor": "fiscal-engine:v1",
                "arredondamento": "nbr5891-half-even-v1",
            },
            "emitente": self.comum.emitente(),
            "documento": self.comum.documento(),
        }
        corpo.update(extra)
        return corpo

    def proc(self, assinado: bytes | str, chave: str, **retorno: Any) -> str:
        """`procEvento*` do evento dado com o retorno dado, como a consulta o lista (sem a declaração XML)."""
        texto = assinado if isinstance(assinado, str) else assinado.decode()
        ret = desenvelopar(self.comum.ret_evento(chave, **retorno), self.perfil.evento)
        proc = nucleo_evento.montar_proc(self.perfil, texto.encode(), ret).decode()
        return proc.split("?>", 1)[1]

    def evento_do_fisco(self, cert_der: bytes, chave: str, tipo: str, sequencia: int = 1) -> bytes:
        """Evento do Fisco com o envelope do leiaute (o `detEvento` é `skip` no XSD); a assinatura não é
        conferida pelo motor, que confere o retorno."""
        ds = "http://www.w3.org/2000/09/xmldsig#"
        valor = base64.b64encode(b"assinatura do fisco").decode()
        certificado = base64.b64encode(cert_der).decode()
        ident = f"ID{tipo}{chave}{sequencia:03d}"
        return (
            f'<{self.perfil.evento_raiz} xmlns="{self.ns}" versao="1.00"><infEvento Id="{ident}">'
            f"<cOrgao>43</cOrgao><tpAmb>2</tpAmb><CNPJ>87958674000181</CNPJ>"
            f"<{self.perfil.ch}>{chave}</{self.perfil.ch}>"
            f"<dhEvento>2026-12-14T10:00:00-03:00</dhEvento><tpEvento>{tipo}</tpEvento>"
            f'<nSeqEvento>{sequencia}</nSeqEvento><detEvento versaoEvento="1.00"><evFisco>'
            f"<descEvento>Evento do Fisco</descEvento></evFisco></detEvento>"
            f'</infEvento><Signature xmlns="{ds}"><SignedInfo><CanonicalizationMethod '
            'Algorithm="http://www.w3.org/TR/2001/REC-xml-c14n-20010315"/><SignatureMethod '
            'Algorithm="http://www.w3.org/2000/09/xmldsig#rsa-sha1"/>'
            f'<Reference URI="#{ident}"><Transforms><Transform '
            'Algorithm="http://www.w3.org/2000/09/xmldsig#enveloped-signature"/><Transform '
            'Algorithm="http://www.w3.org/TR/2001/REC-xml-c14n-20010315"/></Transforms><DigestMethod '
            'Algorithm="http://www.w3.org/2000/09/xmldsig#sha1"/>'
            f"<DigestValue>{valor}</DigestValue></Reference></SignedInfo><SignatureValue>{valor}"
            f"</SignatureValue><KeyInfo><X509Data><X509Certificate>{certificado}</X509Certificate>"
            f"</X509Data></KeyInfo></Signature></{self.perfil.evento_raiz}>"
        ).encode()

    def proc_do_fisco(self, cert_der: bytes, chave: str, tipo: str, **retorno: Any) -> str:
        assinado = self.evento_do_fisco(cert_der, chave, tipo)
        return self.proc(assinado, chave, tpEvento=tipo, nSeqEvento="1", **retorno)

    def autorizador(
        self, estado: dict, *, enviados: list[str] | None = None, **respostas: Any
    ) -> None:
        """Transporte falso: `recepcao`, `consulta`, `evento` e `status` respondem pelo corpo enviado; a lista
        `enviados` recebe o nome de cada chamada."""
        radical = self.perfil.radical

        async def responder(*, url: str, corpo: bytes, timeout_s: float) -> bytes:
            if f"consSit{radical}".encode() in corpo:
                nome = "consulta"
            elif f"consStatServ{radical}".encode() in corpo:
                nome = "status"
            elif f"evento{radical}".encode() in corpo:
                nome = "evento"
            else:
                nome = "recepcao"
            if enviados is not None:
                enviados.append(nome)
            return respostas[nome](corpo)

        estado["impl"] = responder


DOCUMENTOS = [
    Doc(PERFIL_NFCOM, nfcom_comum, "/v1/nfcom/status-servico"),
    Doc(PERFIL_NFAG, nfag_comum, "/v1/nfag/status-servico"),
    Doc(PERFIL_NFGAS, nfgas_comum, "/v1/nfgas/status-servico"),
]
IDS = [doc.slug for doc in DOCUMENTOS]
