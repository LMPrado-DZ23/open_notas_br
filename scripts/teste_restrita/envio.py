"""Envio à Produção Restrita: emitir, consultar, baixar XML e PDF, substituir e cancelar, pela API `/v2` do motor.

Retomável: cada etapa tem uma referência gravada em disco **antes** do envio, e o banco do roteiro guarda a tentativa antes
da rede. Rodar de novo lê o que há; desfecho desconhecido é perguntado à SEFIN (`reconsultar`), nunca reenviado.
"""

from __future__ import annotations

import json
import secrets
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

import httpx
from app.core.xml_seguro import ler_xml_externo
from app.db.models.enums import StatusFatura
from app.db.models.invoice import FiscalDocument, Invoice
from app.db.models.tenant import Tenant, TenantCertificate
from app.nfse.constants import SERIE_API_MAX
from app.nfse.dps import extrair_id, id_dps
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scripts.teste_restrita.conversa import Parada
from scripts.teste_restrita.dados import (
    AMBIENTE,
    DESCRICAO,
    DESCRICAO_SUBSTITUTA,
    LEIAUTE,
    Respostas,
    configuracao,
    conteudo,
)
from scripts.teste_restrita.ensaio import MOTIVO, exigir_homologacao
from scripts.teste_restrita.relatorio import Relatorio

DOCUMENTOS = "/v2/nfse-nacional/documentos"
INCERTOS = frozenset({"processando", "situacao_incerta"})
SEM_NOTA = frozenset({"rejeitado", "erro_envio"})
#: Só valem na retomada, e só quando a operação gravada é a deste roteiro (`_encerrada_pelo_roteiro`).
ENCERRADA = {
    "emissao": "este roteiro já a tinha substituído",
    "substituicao": "este roteiro já a tinha cancelado",
}
#: Faturas que não deixam nota valendo na Produção Restrita. Qualquer outra pode ter uma.
_SEM_NOTA_VALENDO = (StatusFatura.CANCELADA, StatusFatura.REJEITADA, StatusFatura.ERRO)
#: Séries altas, sorteadas uma vez: o banco do teste começa do número 1 e não pode repetir uma DPS já enviada (E0014).
_PRIMEIRA_SERIE = 40_000


@dataclass(slots=True)
class Andamento:
    """O que sobrevive a uma queda. Fica na pasta local, que o git ignora."""

    arquivo: Path
    cnpj: str
    competencia: str
    respostas: dict[str, Any]
    serie: str = field(default_factory=lambda: _serie())
    tenant_id: str = ""
    emissao: str = field(default_factory=lambda: uuid.uuid4().hex)
    substituicao: str = field(default_factory=lambda: uuid.uuid4().hex)
    cancelamento: str = field(default_factory=lambda: uuid.uuid4().hex)

    def gravar(self) -> None:
        dados = {k: v for k, v in asdict(self).items() if k != "arquivo"}
        provisorio = self.arquivo.with_suffix(".tmp")
        provisorio.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")
        provisorio.replace(self.arquivo)

    def renovar(self, etapa: str) -> None:
        """Referência nova para a próxima execução: só quando a SEFIN disse que não há nota ou evento."""
        setattr(self, etapa, uuid.uuid4().hex)
        self.gravar()

    @classmethod
    def ler(cls, arquivo: Path) -> Andamento | None:
        if not arquivo.exists():
            return None
        try:
            return cls(arquivo=arquivo, **json.loads(arquivo.read_text(encoding="utf-8")))
        except (ValueError, TypeError) as exc:
            # Começar do zero aqui poderia emitir a segunda nota.
            raise Parada(
                "o arquivo de andamento do teste está ilegível; não apague a pasta e peça ajuda",
                codigo="ANDAMENTO",
            ) from exc

    def as_respostas(self) -> Respostas:
        return Respostas.de_dict(self.respostas)


def _serie() -> str:
    return str(_PRIMEIRA_SERIE + secrets.randbelow(SERIE_API_MAX - _PRIMEIRA_SERIE + 1))


# ------------------------------------------------------------------------------------------- preparo do motor


async def preparar(
    sessoes: async_sessionmaker[AsyncSession], andamento: Andamento, pfx: bytes, senha: str
) -> str:
    """Empresa, configuração de homologação e certificado no banco do roteiro. Devolve a chave de API desta execução."""
    from app.certificates import service as certificados
    from app.tenants import service as tenants
    from app.tenants.schemas import TenantCreate

    await apagar_certificados(sessoes)
    escopos = ["leitura", "emissao"]
    async with sessoes() as sessao:
        if andamento.tenant_id:
            tenant_id = uuid.UUID(andamento.tenant_id)
            if await sessao.get(Tenant, tenant_id) is None:
                raise Parada(
                    "o banco do teste foi apagado no meio: a nota anterior pode existir na SEFIN. Peça ajuda antes de "
                    "recomeçar",
                    codigo="BANCO",
                )
            _, chave = await tenants.rotacionar_chave(sessao, tenant_id, escopos=escopos)
        else:
            # O andamento é gravado antes da primeira nota: nota no banco sem andamento é de um teste que o perdeu.
            aberta = select(Invoice.id).where(Invoice.status.not_in(_SEM_NOTA_VALENDO)).limit(1)
            if await sessao.scalar(aberta) is not None:
                raise Parada(
                    "o banco do teste guarda uma nota de um teste que não terminou, mas a pasta com o andamento dele sumiu. "
                    'Nada foi enviado agora. Devolva a pasta (veja a Lixeira) ou siga "Recomeçar do zero" no manual',
                    codigo="SEM_ANDAMENTO",
                )
            novo = TenantCreate(slug=f"teste-{andamento.emissao[:12]}", nome="Teste")
            tenant, chave, _ = await tenants.criar_tenant(sessao, novo, escopos=escopos)
            tenant_id = tenant.id
            config = configuracao(andamento.as_respostas(), serie=andamento.serie)
            await tenants.definir_config_fiscal(
                sessao,
                tenant_id,
                {
                    campo: getattr(config, campo)
                    for campo in (
                        "municipio_ibge",
                        "ambiente",
                        "aderente_emissor_nacional",
                        "aderente_confirmado_em",
                        "simples_nacional",
                        "optante_mei",
                        "regime_tributario",
                        "serie_dps",
                        "inscricao_municipal",
                        "codigo_tributacao_nacional",
                    )
                },
            )
        await certificados.registrar(sessao, tenant_id, apelido="teste", pfx=pfx, senha=senha)
        await sessao.commit()
    andamento.tenant_id = str(tenant_id)
    andamento.gravar()
    return chave


async def apagar_certificados(sessoes: async_sessionmaker[AsyncSession]) -> None:
    from app.certificates import service as certificados

    async with sessoes() as sessao:
        for registro in (await sessao.scalars(select(TenantCertificate))).all():
            await certificados.remover(sessao, registro.tenant_id, registro.id)
        await sessao.commit()


def dps_assinada(sessoes: async_sessionmaker[AsyncSession]) -> Callable[[str], Awaitable[str]]:
    """O `Id` da DPS que o motor assinou para a referência: a prova de qual nota é a esperada."""
    from app.api.v2.nfse import MODELO, chave_da_fatura

    async def identificador(referencia: str) -> str:
        async with sessoes() as sessao:
            xml = await sessao.scalar(
                select(FiscalDocument.xml_assinado)
                .join(Invoice, Invoice.id == FiscalDocument.invoice_id)
                .where(Invoice.idempotency_key == chave_da_fatura(MODELO, referencia))
            )
        return extrair_id((xml or "").encode()) or ""

    return identificador


# ------------------------------------------------------------------------------------------- etapas


class _Api:
    def __init__(self, cliente: httpx.AsyncClient, chave: str) -> None:
        self._cliente = cliente
        self._cabecalho = {"X-API-Key": chave}

    async def ler(self, caminho: str) -> dict[str, Any] | None:
        resposta = await self._cliente.get(DOCUMENTOS + caminho, headers=self._cabecalho)
        return None if resposta.status_code == 404 else self._json(resposta)

    async def arquivo(self, caminho: str) -> bytes:
        resposta = await self._cliente.get(DOCUMENTOS + caminho, headers=self._cabecalho)
        self._conferir(resposta)
        return resposta.content

    async def pedir(
        self, caminho: str, corpo: dict[str, Any] | None = None, *, referencia: str = ""
    ) -> dict[str, Any] | None:
        """`None` quando o motor não sabe o desfecho: quem chama pergunta, não repete."""
        cabecalho = self._cabecalho | ({"Idempotency-Key": referencia} if referencia else {})
        resposta = await self._cliente.post(DOCUMENTOS + caminho, json=corpo, headers=cabecalho)
        if resposta.is_error and resposta.json().get("pode_ter_sido_processada"):
            return None
        return self._json(resposta)

    def _json(self, resposta: httpx.Response) -> dict[str, Any]:
        self._conferir(resposta)
        return resposta.json()

    @staticmethod
    def _conferir(resposta: httpx.Response) -> None:
        if not resposta.is_error:
            return
        erro = resposta.json()
        detalhes = [d for d in erro.get("detalhes") or [] if isinstance(d, dict)]
        regras = ", ".join(str(d["regra"]) for d in detalhes if d.get("regra"))
        raise Parada(
            str(erro.get("detail") or erro.get("title") or "o motor recusou o pedido"),
            codigo=regras or str(erro.get("codigo") or resposta.status_code),
        )


@dataclass(slots=True)
class Envio:
    """As etapas na ordem. `consultar` pergunta a nota à SEFIN pela chave, com o certificado que está na memória."""

    cliente: httpx.AsyncClient
    chave_de_api: str
    andamento: Andamento
    relatorio: Relatorio
    pasta: Path
    consultar: Callable[[str], bytes]
    dps_assinada: Callable[[str], Awaitable[str]]

    async def executar(self) -> None:
        api = _Api(self.cliente, self.chave_de_api)
        andamento = self.andamento
        nota = await self._nota(
            api,
            "Emissão",
            "emissao",
            "",
            {"ambiente": AMBIENTE.value, **self._pedido(andamento.emissao, DESCRICAO)},
        )
        self._anotar_nota("Emissão", nota, await self._baixar(api, nota, andamento.emissao, "nota"))

        xml = self.consultar(str(nota["chave"]))
        await self._conferir_identidade(xml, nota, andamento.emissao)
        exigir_homologacao(xml)
        self.relatorio.anotar(
            "Consulta",
            "PASSOU",
            codigo=self._codigo(xml),
            leiaute=LEIAUTE.value,
            detalhe="a SEFIN devolveu a mesma nota pela chave",
        )
        self.relatorio.anotar(
            "XML e PDF", "PASSOU", detalhe="nota.xml e nota.pdf na pasta local desta execução"
        )

        substituta = await self._nota(
            api,
            "Substituição",
            "substituicao",
            f"/{andamento.emissao}/substituicao",
            {
                "cMotivo": "99",
                "xMotivo": MOTIVO,
                **self._pedido(andamento.substituicao, DESCRICAO_SUBSTITUTA),
            },
        )
        original = await api.ler(f"/{andamento.emissao}")
        if original is not None and original["estado"] != "cancelado":
            # A SEFIN cancela a antiga ao aceitar a substituta; a prova disso se busca pela substituta.
            await api.pedir(f"/{andamento.substituicao}/reconsultar")
            original = await api.ler(f"/{andamento.emissao}")
        if original is None or original["estado"] != "cancelado":
            raise self._incerto("a substituta existe, mas a SEFIN não confirmou o fim da primeira")
        self._anotar_nota(
            "Substituição",
            substituta,
            await self._baixar(api, substituta, andamento.substituicao, "nota-substituta"),
            extra="; a primeira nota ficou cancelada",
        )
        await self._cancelar(api)

    def _pedido(self, referencia: str, descricao: str) -> dict[str, Any]:
        andamento = self.andamento
        corpo = conteudo(
            andamento.as_respostas(),
            cnpj=andamento.cnpj,
            competencia=date.fromisoformat(andamento.competencia),
            descricao=descricao,
        )
        return {"referencia": referencia, **corpo.model_dump(mode="json", exclude_none=True)}

    async def _nota(
        self, api: _Api, nome: str, etapa: str, caminho: str, corpo: dict[str, Any]
    ) -> dict[str, Any]:
        """A nota autorizada desta etapa: a que já existe, a que a SEFIN confirma ou, sem nenhuma, a que sai agora."""
        referencia = corpo["referencia"]
        nota = await api.ler(f"/{referencia}")
        ja_existia = nota is not None
        if nota is None:
            nota = await api.pedir(caminho, corpo, referencia=referencia)
        if nota is None or nota["estado"] in INCERTOS:
            nota = await api.pedir(f"/{referencia}/reconsultar")
        if nota is None or nota["estado"] in INCERTOS:
            raise self._incerto(f"{nome}: a SEFIN não disse se a nota existe")
        if nota["estado"] in SEM_NOTA:
            self.andamento.renovar(etapa)
            codigo, motivo = _recusa(nota.get("rejeicao"))
            raise Parada(
                f"{nome} recusada: {motivo}. Nenhuma nota foi gerada nesta etapa", codigo=codigo
            )
        if nota["estado"] == "autorizado":
            retomada = "continuou de uma execução anterior" if ja_existia else ""
        elif ja_existia and await self._encerrada_pelo_roteiro(api, etapa, nota["estado"]):
            retomada = f"continuou de uma execução anterior: {ENCERRADA[etapa]}"
        else:
            raise Parada(
                f"{nome}: a nota está em um estado que o roteiro não esperava ({nota['estado']}). "
                "Nada mais será enviado; peça ajuda com este relatório",
                codigo="ESTADO",
            )
        return nota | {"retomada": retomada}

    async def _encerrada_pelo_roteiro(self, api: _Api, etapa: str, estado: str) -> bool:
        """A nota saiu de `autorizado` por uma operação que este andamento gravou, e não por outra pessoa ou sistema."""
        andamento = self.andamento
        if etapa == "emissao":
            substituta = await api.ler(f"/{andamento.substituicao}")
            return (
                estado == "cancelado"
                and substituta is not None
                and substituta["estado"] not in SEM_NOTA
            )
        eventos: Any = await api.ler(f"/{andamento.substituicao}/eventos")
        do_evento = {"cancelado": "registrado", "cancelamento_pendente": "situacao_incerta"}
        return any(
            evento["idempotencia"] == andamento.cancelamento
            and evento["estado"] == do_evento.get(estado)
            for evento in eventos or []
        )

    async def _conferir_identidade(self, xml: bytes, nota: dict[str, Any], referencia: str) -> None:
        """A nota recebida é a da chave informada e nasceu da DPS que o motor assinou para esta etapa."""
        andamento = self.andamento
        assinada = await self.dps_assinada(referencia)
        # Cidade, CNPJ e série deste teste; os 15 dígitos finais são o número da DPS.
        deste_teste = id_dps(
            andamento.as_respostas().municipio, andamento.cnpj, andamento.serie, 0
        )[:-15]
        recebida = ler_xml_externo(xml).find(".//{*}infDPS")
        if (
            self._chave(xml) != nota["chave"]
            or not assinada.startswith(deste_teste)
            or recebida is None
            or recebida.get("Id") != assinada
        ):
            raise Parada(
                "a nota recebida não é a que o roteiro emitiu. Nada mais será enviado; peça ajuda com este relatório",
                codigo="NOTA_TROCADA",
            )

    async def _baixar(self, api: _Api, nota: dict[str, Any], referencia: str, nome: str) -> bytes:
        xml = await api.arquivo(f"/{referencia}/xml")
        exigir_homologacao(xml)
        # A DPS volta inteira dentro da nota: é a que a SEFIN recebeu.
        enviada = ler_xml_externo(xml).find(".//{*}DPS")
        if enviada is None or enviada.get("versao") != LEIAUTE.value:
            raise Parada(f"a DPS enviada não está no leiaute {LEIAUTE.value}", codigo="LEIAUTE")
        await self._conferir_identidade(xml, nota, referencia)
        # Só a nota conferida vai para a pasta da pessoa.
        (self.pasta / f"{nome}.xml").write_bytes(xml)
        (self.pasta / f"{nome}.pdf").write_bytes(await api.arquivo(f"/{referencia}/pdf"))
        return xml

    def _anotar_nota(self, nome: str, nota: dict[str, Any], xml: bytes, *, extra: str = "") -> None:
        retomada = f"; {nota['retomada']}" if nota["retomada"] else ""
        self.relatorio.anotar(
            nome,
            "PASSOU",
            codigo=self._codigo(xml),
            leiaute=LEIAUTE.value,
            detalhe=f"autorizada em homologação; enviada e devolvida no 1.02{extra}{retomada}",
        )

    async def _cancelar(self, api: _Api) -> None:
        andamento = self.andamento
        caminho = f"/{andamento.substituicao}/eventos"
        pedido = {
            "tipo": "cancelamento",
            "idempotencia": andamento.cancelamento,
            "dados": {"c_motivo": "9", "x_motivo": MOTIVO},
        }
        # A mesma idempotência: o motor devolve o pedido que já existe e só transmite o que a SEFIN provou não ter.
        evento = await api.pedir(caminho, pedido)
        if evento is None or evento["estado"] == "situacao_incerta":
            evento = await api.pedir(f"{caminho}/{andamento.cancelamento}/reconsultar")
            if evento is not None and evento["estado"] == "nao_registrado":
                evento = await api.pedir(caminho, pedido)
        if evento is None or evento["estado"] == "situacao_incerta":
            raise self._incerto("Cancelamento: a SEFIN não disse se o registrou")
        if evento["estado"] != "registrado":
            andamento.renovar("cancelamento")
            codigo, motivo = _recusa(evento.get("rejeicao"))
            raise Parada(
                f"Cancelamento recusado: {motivo}. A segunda nota continua válida no teste",
                codigo=codigo,
            )
        xml = await api.arquivo(f"{caminho}/cancelamento/{evento['sequencia'] or 1}/xml")
        (self.pasta / "cancelamento.xml").write_bytes(xml)
        final = await api.ler(f"/{andamento.substituicao}")
        if final is None or final["estado"] != "cancelado":
            raise self._incerto("Cancelamento: o evento existe e a nota não aparece cancelada")
        self.relatorio.anotar(
            "Cancelamento",
            "PASSOU",
            codigo="e101101",
            leiaute=str(ler_xml_externo(xml).get("versao") or ""),
            detalhe="evento registrado; as duas notas do teste estão canceladas",
        )

    @staticmethod
    def _incerto(motivo: str) -> Parada:
        return Parada(
            f"{motivo}. Nada será reenviado: espere 10 minutos e rode o mesmo comando, que ele pergunta de novo",
            codigo="SEM_DESFECHO",
        )

    @staticmethod
    def _chave(xml: bytes) -> str:
        nota = ler_xml_externo(xml).find("{*}infNFSe")
        return "" if nota is None else str(nota.get("Id") or "").removeprefix("NFS")

    @staticmethod
    def _codigo(xml: bytes) -> str:
        return f"cStat {ler_xml_externo(xml).findtext('{*}infNFSe/{*}cStat') or '(ausente)'}"


def _recusa(rejeicao: dict[str, Any] | None) -> tuple[str, str]:
    """O código e o texto literais da SEFIN; sem eles, o motivo que o motor gravou."""
    dados = rejeicao or {}
    return str(dados.get("cStat") or "RECUSA"), str(dados.get("xMotivo") or "sem motivo informado")


__all__ = ["Andamento", "Envio", "apagar_certificados", "dps_assinada", "preparar"]
