"""Reforma tributária (IBS/CBS) na NF-e: o que este repositório pode e o que não pode afirmar.

Situação medida em 2026-12-01, sem interpretação:

- O leiaute NF-e 4.00 presente em `tests/fixtures/schemas/nfe-4.00/` **permite** o grupo de reforma:
  `leiauteNFe_v4.00.xsd:5251` declara `<xs:element name="IBSCBS" type="TTribNFe" minOccurs="0">`, e o tipo
  `TTribNFe` (`DFeTiposBasicos_v1.00.xsd:310`) exige `CST` e `cClassTrib` **quando o grupo existe**.
- Permitir não é exigir. Nada nesses arquivos diz que uma competência específica passe a **obrigar** o
  grupo, nem qual é a data de início da obrigatoriedade.
- `sources/manifest.yaml` **não** contém pacote oficial do PL da NF-e (só as fontes da NFS-e/RTC). Os XSD
  têm hash em `data/xsd_manifest.json`, o que prova integridade — não prova vigência.

Conclusão que o código adota: emitir com IBS/CBS é `BLOCKED` por falta de fonte oficial de vigência. Não se
inventa grupo, `CST` nem `cClassTrib`; a emissão **recusa** com mensagem que cita o que falta. Quando o
pacote oficial do PL entrar em `sources/` com hash, esta recusa é substituída pela emissão validada contra
o XSD — e o teste que hoje exige a recusa passa a exigir o grupo.
"""

from __future__ import annotations

from app.nfe.base import ErroDeNFe

#: Texto único da recusa. Citar arquivo e linha é o que permite conferir sem acreditar.
MOTIVO = (
    "emissão de NF-e com IBS/CBS está bloqueada: o leiaute presente permite o grupo "
    "(IBSCBS minOccurs=0 em tests/fixtures/schemas/nfe-4.00/leiauteNFe_v4.00.xsd:5251), mas "
    "sources/manifest.yaml não traz o pacote oficial do PL com a data de vigência. "
    "Sem fonte oficial com hash não se emite CST/cClassTrib por inferência."
)


class ReformaSemFonte(ErroDeNFe):
    """Pedido de emissão com IBS/CBS sem fonte oficial de vigência no repositório."""


def recusar_sem_fonte() -> None:
    """Levanta a recusa padrão. Existe para que a mensagem não seja reescrita em cada chamador."""
    raise ReformaSemFonte(MOTIVO)
