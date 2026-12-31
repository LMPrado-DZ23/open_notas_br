"""Documento fiscal autorizado com a chave de acesso já estreitada.

`FiscalDocument.chave` é `str | None` no ORM porque um documento pode existir antes da
autorização. Depois de autorizado, a chave **é** obrigatória — e tanto o cancelamento quanto os
eventos da NFS-e dependem disso.

Antes de existir este tipo, as duas rotinas garantiam a chave em tempo de execução
(`if documento is None or not documento.chave: raise`) e depois continuavam usando
`documento.chave`, que para o `mypy` seguia sendo `str | None`. O invariante existia só na
cabeça de quem leu: qualquer refatoração que movesse o `raise` reintroduzia o `None` no lugar
onde ele vira `TypeError` ou, pior, `"None"` no XML assinado.

Carregar a chave ao lado do documento põe o invariante no tipo.

`versao_leiaute` (ADR 0017): em produção, o evento de uma NFS-e sai na versão do leiaute em que ela foi autorizada e vai
ao endpoint daquela versão. A fonte é o XML autorizado (`NFSe/@versao`); sem ele (documento reconciliado só com a
DPS), a DPS assinada. Não há regra pública que diga se o endpoint v2 aceita evento de nota do 1.01 ou o
contrário — usar a versão da própria nota evita depender disso. Na Produção Restrita o evento sai sempre em 1.02.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.db.models.invoice import FiscalDocument
from app.nfse.constants import VersaoLeiaute
from app.nfse.leiaute import versao_do_xml, versao_no_ambiente


@dataclass(frozen=True, slots=True)
class DocumentoAutorizado:
    """Documento autorizado + chave de acesso não nula."""

    documento: FiscalDocument
    chave: str

    @property
    def versao_leiaute(self) -> VersaoLeiaute:
        """Versão do evento desta nota: a dela (XML autorizado, senão a DPS assinada, senão 1.01), no ambiente dela.

        Os dois XML vazios não acontecem no fluxo nacional (a autorização grava `xml_autorizado` da resposta e a
        reconciliação também), só em linha anterior ao motor gravar XML — que é do 1.01, o único leiaute de então.
        """
        da_nota = versao_do_xml(self.documento.xml_autorizado or self.documento.xml_assinado)
        return versao_no_ambiente(self.documento.ambiente, da_nota)
