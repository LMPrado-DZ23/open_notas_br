"""O `evento` da NFS-e no formato de `evento_v1.01.xsd`, montado à mão: não usa o código que o confere."""

from __future__ import annotations

import re
from typing import Any

NS = "http://www.sped.fazenda.gov.br/nfse"


def evento_xml(
    chave: str,
    codigo: str = "101101",
    sequencia: int | str = 1,
    *,
    tp_amb: str = "2",
    grupo: str = "",
    extra: str = "",
    id_evento: str | None = None,
) -> bytes:
    """`grupo`: os campos do `e<codigo>`; `extra`: texto livre no `verAplic`, para distinguir ou engordar o XML."""
    identificador = id_evento or f"EVT{chave}{codigo}001"
    return (
        f'<?xml version="1.0" encoding="UTF-8"?><evento xmlns="{NS}" versao="1.01">'
        f'<infEvento Id="{identificador}"><verAplic>sefin{extra}</verAplic><ambGer>2</ambGer>'
        f"<nSeqEvento>{sequencia}</nSeqEvento><dhProc>2026-12-01T12:01:00-03:00</dhProc><nDFSe>1</nDFSe>"
        f'<pedRegEvento versao="1.01"><infPedReg Id="PRE{chave}{codigo}"><tpAmb>{tp_amb}</tpAmb>'
        f"<verAplic>n</verAplic><dhEvento>2026-12-01T12:00:00-03:00</dhEvento><CNPJAutor>{'0' * 14}</CNPJAutor>"
        f"<chNFSe>{chave}</chNFSe><e{codigo}><xDesc>descricao</xDesc>{grupo}</e{codigo}>"
        "</infPedReg></pedRegEvento></infEvento></evento>"
    ).encode()


def evento_do_pedido(pedido: bytes, sequencia: int | str = 1, **mudancas: Any) -> tuple[str, bytes]:
    """`(código, evento)` como a SEFIN responderia ao pedido: mesma chave, tipo, ambiente e campos."""
    texto = pedido.decode()

    def campo(nome: str) -> str:
        achado = re.search(rf"<{nome}>(.*?)</{nome}>", texto)
        assert achado is not None, nome
        return achado.group(1)

    codigo = re.search(r"<e(\d{6})>", texto)
    assert codigo is not None
    grupo = re.search(rf"<e{codigo.group(1)}><xDesc>.*?</xDesc>(.*?)</e{codigo.group(1)}>", texto)
    assert grupo is not None
    dados = {"tp_amb": campo("tpAmb"), "grupo": grupo.group(1), **mudancas}
    return codigo.group(1), evento_xml(campo("chNFSe"), codigo.group(1), sequencia, **dados)


#: O que não prova o evento 1 de `codigo` da nota `chave`, por motivo. Cada um muda uma coisa só.
def sem_prova(chave: str, codigo: str, grupo: str = "") -> dict[str, bytes]:
    outra, outro = chave[:-1] + str((int(chave[-1]) + 1) % 10), "203202"
    certo = evento_xml(chave, codigo, grupo=grupo)
    return {
        "outra-nota": certo.replace(f"<chNFSe>{chave}<".encode(), f"<chNFSe>{outra}<".encode()),
        "id-de-outra-nota": evento_xml(
            chave, codigo, grupo=grupo, id_evento=f"EVT{outra}{codigo}001"
        ),
        "id-de-outro-tipo": evento_xml(
            chave, codigo, grupo=grupo, id_evento=f"EVT{chave}{outro}001"
        ),
        "outro-tipo": certo.replace(f"<e{codigo}>".encode(), f"<e{outro}>".encode()).replace(
            f"</e{codigo}>".encode(), f"</e{outro}>".encode()
        ),
        "dois-grupos": certo.replace(b"</infPedReg>", f"<e{outro}/></infPedReg>".encode()),
        "outra-sequencia": evento_xml(chave, codigo, "007", grupo=grupo),
        "sequencia-ilegivel": evento_xml(chave, codigo, "x", grupo=grupo),
        "outro-ambiente": evento_xml(chave, codigo, tp_amb="1", grupo=grupo),
        "sem-ambiente": certo.replace(b"<tpAmb>2</tpAmb>", b""),
        "fora-do-pedido": (
            f'<evento xmlns="{NS}"><infEvento Id="EVT{chave}{codigo}001"><nSeqEvento>1</nSeqEvento>'
            f"<tpAmb>2</tpAmb><chNFSe>{chave}</chNFSe><e{codigo}/></infEvento></evento>"
        ).encode(),
        "dois-infevento": certo.replace(b"</infEvento>", b"</infEvento><infEvento/>"),
        "outra-raiz": certo.replace(b"<evento ", b"<retorno ").replace(b"</evento>", b"</retorno>"),
        "sem-namespace": certo.replace(f' xmlns="{NS}"'.encode(), b""),
        "ilegivel": certo[:-20],
        "vazio": b"",
        "com-dtd": certo.replace(b"<evento ", b"<!DOCTYPE evento><evento ", 1),
        "em-latin-1": certo.replace(b"UTF-8", b"ISO-8859-1").replace(
            b"descricao", "descrição".encode("latin-1")
        ),
        "fora-de-utf8": certo.replace(b"descricao", b"descri\xe7\xe3o\x00"),
    }


MOTIVOS_SEM_PROVA = tuple(sem_prova("1" * 50, "101101"))
