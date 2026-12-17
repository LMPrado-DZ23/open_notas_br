"""Núcleo comum dos DF-e de serviço continuado da SVRS: NFCom (62), NFAg (75) e NFGás (76); a NF3e (66) a seguir.

Os quatro documentos têm o **mesmo desenho** nos seus MOC (Visão Geral, capítulos 3 a 7 e 9 a 11, lidos lado a lado
em `sources/oficiais/nfcom-2026-12-13/` e `sources/oficiais/insumos-2026-12-03/{nfag,nfgas}/`):

- recepção **síncrona de uma nota**, em GZip + Base64, sem lote nem recibo (§4.2);
- consulta da situação (`consSit*`, §4.3) e status do serviço (`consStatServ*`, §4.4), em XML puro;
- registro de eventos genérico (`evento*`, §5), com o cancelamento (110111, sequência 1) como evento do emitente;
- protocolo de **16** dígitos (§7.4), `cStat` 100/150 de autorização, 204/539 de duplicidade, 101 cancelada e 217
  não consta; evento 135/134/136 registrado e 631 duplicado;
- chave de 44 com `cNF` de 7 e `nSiteAutoriz` (§2.1.3); QR Code com `sign` RSA-SHA1 da chave no off-line (§9.2.2);
- contingência off-line (`tpEmis` 2, §11) com transmissão posterior pela mesma chave.

O que muda de um documento para outro é **nome**: o radical das tags (`NFCom`, `NFAg`, `NFGas`), o namespace, a
pasta dos XSD, o prefixo do `Id` (o XSD da NFAg pede `NFAG` em caixa alta e o da NFGás, `NFGas`), as entradas do
registro SOAP e os serviços da tabela `webservices_sefaz`. Isso é o `Perfil`; o resto deste pacote recebe o perfil
e não sabe qual documento está tratando. O que é do leiaute de cada um — o pedido, o gerador, o DANFE — fica no
pacote do documento.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.core.servicos_soap import ServicoSoap
from app.db.models.enums import TipoDocumento
from app.db.models.webservice_sefaz import ServicoSefaz


class ErroLeiaute(ValueError):
    """O documento não cabe no leiaute (XSD ou regra do MOC): erro do pedido, nunca do servidor.

    `regra` cita a fonte (regra do Anexo I, XSD) que recusou; vai em `detalhes[].regra` da resposta.
    """

    def __init__(self, mensagem: str, *, regra: str) -> None:
        super().__init__(mensagem)
        self.regra = regra


@dataclass(frozen=True, slots=True)
class Perfil:
    """O que distingue um DF-e da família: nomes, leiaute e serviços. Nada de regra de negócio."""

    #: Modelo na chave (`mod`): "62", "75", "76".
    modelo: str
    #: Valor em `tenants.producao_modelos`, no circuito e no `/v2` ("nfcom", "nfag", "nfgas").
    slug: str
    #: Radical das tags do leiaute: `NFCom` dá `infNFCom`, `protNFCom`, `chNFCom`, `consSitNFCom` etc.
    radical: str
    #: Nome do documento nas mensagens ("NFCom", "NFAg", "NFGás").
    rotulo: str
    #: Manual citado nas mensagens ("MOC NFCom 1.00a").
    moc: str
    ns: str
    versao: str
    #: Pasta dos XSD em `src/notasbr/schemas/`.
    pasta_xsd: str
    #: Fonte citada quando o XSD recusa o documento montado.
    regra_xsd: str
    #: Prefixo do atributo `Id` do `inf*` (padrão do XSD: `NFCom`, `NFAG`, `NFGas`).
    prefixo_id: str
    tipo_documento: TipoDocumento
    #: Formato do documento auxiliar em `app.danfe` (`danfecom`, `danfag`, `danfgas`).
    formato_pdf: str
    #: Erro do leiaute do documento (subclasse de `ErroLeiaute`).
    erro: type[ErroLeiaute]
    recepcao: ServicoSoap
    consulta: ServicoSoap
    evento: ServicoSoap
    #: Status do serviço (§4.4); `None` quando o documento não o oferece.
    status: ServicoSoap | None
    ws_recepcao: ServicoSefaz
    ws_consulta: ServicoSefaz
    ws_evento: ServicoSefaz
    ws_status: ServicoSefaz | None
    #: Página oficial de serviços extraída (`scripts.extrair_servicos_svrs`): autorizador da UF e URL do QR Code.
    arquivo_servicos: Path
    #: Eventos de marcação do Fisco da "Relação dos Tipos de Evento" (§3.6.1 de cada MOC): `tpEvento` e descrição.
    eventos_fisco: tuple[tuple[str, str], ...] = ()
    #: Quem referencia o documento no faturamento conjunto, como a regra L09 do MOC o nomeia ("NFCom de
    #: Cofaturamento", "NFAg de Faturamento Conjunto", "NFGas Agregadora").
    faturamento_conjunto: str = ""

    @property
    def inf(self) -> str:
        return f"inf{self.radical}"

    @property
    def supl(self) -> str:
        return f"inf{self.radical}Supl"

    @property
    def qrcod(self) -> str:
        return f"qrCod{self.radical}"

    @property
    def ch(self) -> str:
        return f"ch{self.radical}"

    @property
    def prot(self) -> str:
        return f"prot{self.radical}"

    @property
    def proc(self) -> str:
        """Raiz do documento processado: `nfcomProc`, `nfagProc`, `nfgasProc` (minúsculo, como o XSD)."""
        return f"{self.radical.lower()}Proc"

    @property
    def cons_sit(self) -> str:
        return f"consSit{self.radical}"

    @property
    def cons_stat(self) -> str:
        return f"consStatServ{self.radical}"

    @property
    def evento_raiz(self) -> str:
        return f"evento{self.radical}"

    @property
    def ret_evento(self) -> str:
        return f"retEvento{self.radical}"

    @property
    def proc_evento(self) -> str:
        return f"procEvento{self.radical}"

    @property
    def ev_canc(self) -> str:
        return f"evCanc{self.radical}"

    @property
    def fin(self) -> str:
        """Finalidade do documento no `ide`: `finNFCom`, `finNFAg`, `finNFGas`."""
        return f"fin{self.radical}"

    def descricao_fisco(self, tipo: str) -> str:
        """Descrição do MOC; tipo fora da relação do perfil (gravado antes de uma mudança dela) vai pelo código."""
        return dict(self.eventos_fisco).get(tipo, f"evento do Fisco {tipo}")

    def xsd(self, raiz: str) -> str:
        """Nome do arquivo XSD de uma raiz: `xsd("nfcom")` = `nfcom_v1.00.xsd`."""
        return f"{raiz}_v{self.versao}.xsd"


__all__ = ["ErroLeiaute", "Perfil"]
