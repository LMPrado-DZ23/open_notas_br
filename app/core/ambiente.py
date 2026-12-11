"""Ambiente fiscal → `tpAmb` do leiaute: uma fonte só.

O banco e a API guardam o ambiente por **nome** (`AmbienteFiscal`: "producao"/"homologacao"); o leiaute dos DF-e e
a tabela `webservices_sefaz` usam o **código** `tpAmb` (1 = produção, 2 = homologação — MOC 7.0 NF-e, campo
B24/`tpAmb`; MOC CT-e 4.00 e MDF-e 3.00b, mesmo domínio). Comparar o nome com "1"/"2" foi o defeito que mandava o
evento de NF-e de produção com `tpAmb=2` ao endpoint de produção. Valor fora do enum é erro, nunca "2" por omissão.
"""

from __future__ import annotations

from app.db.models.enums import AmbienteFiscal

_CODIGO = {AmbienteFiscal.PRODUCAO: "1", AmbienteFiscal.HOMOLOGACAO: "2"}


def tp_amb(ambiente: AmbienteFiscal | str) -> str:
    """`tpAmb` do ambiente fiscal; `ValueError` para nome desconhecido."""
    return _CODIGO[AmbienteFiscal(ambiente)]


__all__ = ["tp_amb"]
