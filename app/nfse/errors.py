"""Erros da SEFIN Nacional normalizados.

A API responde erro em formatos variados (`erros`, `erro`, lista solta, chaves em
maiúscula ou minúscula). Tudo é convertido para `MensagemSefin`, porque quem chama
precisa do **código** (ex.: `E0312`) e não de uma string para dar `split`.

A distinção que mais importa está em `TipoErroFiscal`:

- `REJEICAO` — a SEFIN analisou e recusou. Reenviar igual não resolve.
- `INDISPONIVEL` — não foi processado. Pode reenviar.
- `AMBIGUO` — a conexão caiu depois do envio. **A nota pode existir.** Antes de
  reenviar, é obrigatório consultar a DPS pela chave; senão a retentativa gera
  documento duplicado.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class TipoErroFiscal(StrEnum):
    VALIDACAO_LOCAL = "validacao_local"
    REJEICAO = "rejeicao"
    AUTENTICACAO = "autenticacao"
    INDISPONIVEL = "indisponivel"
    AMBIGUO = "ambiguo"
    RESPOSTA_INVALIDA = "resposta_invalida"


@dataclass(slots=True)
class MensagemSefin:
    """Uma mensagem de erro ou alerta devolvida pela SEFIN."""

    codigo: str | None
    descricao: str
    complemento: str | None = None

    def texto(self) -> str:
        prefixo = f"[{self.codigo}] " if self.codigo else ""
        sufixo = f" — {self.complemento}" if self.complemento else ""
        return f"{prefixo}{self.descricao}{sufixo}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "codigo": self.codigo,
            "descricao": self.descricao,
            "complemento": self.complemento,
        }


#: A Produção Restrita mantém cadastro de contribuintes próprio, que muitas
#: prefeituras não atualizam. Recusas sobre o cadastro do prestador podem não
#: ocorrer em produção. Repassar isso ao usuário evita caçar defeito inexistente.
AVISO_HOMOLOGACAO = (
    "Esta recusa veio da homologação (Produção Restrita), que usa um cadastro de "
    "contribuintes próprio, frequentemente desatualizado. Recusas sobre inscrição "
    "municipal, estabelecimento ou situação do CNPJ podem não acontecer em produção. "
    "Recusas sobre dados da nota (serviço, valores, tomador) ocorrem nos dois ambientes."
)

_CODIGOS_CADASTRAIS = frozenset({"E0120", "E0084", "E0010", "E0312"})


@dataclass(eq=False)
class ErroSefin(Exception):
    """Erro de comunicação ou de recusa da SEFIN."""

    tipo: TipoErroFiscal
    resumo: str
    mensagens: list[MensagemSefin] = field(default_factory=list)
    http_status: int | None = None
    corpo: str | None = None
    ambiente: str | None = None  # "1" produção, "2" homologação

    def __post_init__(self) -> None:
        super().__init__(self.resumo)

    def __str__(self) -> str:
        detalhes = "; ".join(m.texto() for m in self.mensagens)
        return f"{self.resumo}: {detalhes}" if detalhes else self.resumo

    @property
    def pode_ter_sido_processada(self) -> bool:
        """True quando reenviar sem consultar pode duplicar documento."""
        return self.tipo is TipoErroFiscal.AMBIGUO

    @property
    def transitorio(self) -> bool:
        return self.tipo in (TipoErroFiscal.INDISPONIVEL, TipoErroFiscal.AMBIGUO)

    @property
    def indica_duplicidade(self) -> bool:
        texto = " ".join(m.texto().lower() for m in self.mensagens)
        return any(
            chave in texto for chave in ("já existe", "ja existe", "duplic", "já foi", "ja foi")
        )

    @property
    def codigos(self) -> list[str]:
        return [m.codigo for m in self.mensagens if m.codigo]

    def as_dict(self) -> dict[str, Any]:
        dados: dict[str, Any] = {
            "tipo": self.tipo.value,
            "resumo": self.resumo,
            "http_status": self.http_status,
            "mensagens": [m.as_dict() for m in self.mensagens],
            "pode_ter_sido_processada": self.pode_ter_sido_processada,
            "transitorio": self.transitorio,
        }
        if self.ambiente == "2" and _CODIGOS_CADASTRAIS & set(self.codigos):
            dados["aviso_homologacao"] = AVISO_HOMOLOGACAO
        return dados


#: Limite de tamanho de uma mensagem. Resposta de erro de servidor web pode vir
#: como página HTML inteira: sem limite, isso entra no banco, no log e no webhook.
LIMITE_MENSAGEM = 300


#: Orientação prática para códigos que o operador não consegue resolver lendo a
#: descrição da SEFIN. Todas as entradas abaixo foram observadas em chamadas reais
#: contra a Produção Restrita (ver docs/REFERENCIAS.md §14).
ORIENTACAO_POR_CODIGO: dict[str, str] = {
    "E1235": (
        "a DPS foi recusada por falha de schema XML. Confira a versão do leiaute "
        "vigente no ambiente e valide o XML contra o XSD oficial correspondente; "
        "não altere a versão sem confirmar a data de implantação."
    ),
    "E0312": (
        "o serviço informado não está administrado pelo município de incidência. "
        "Causa mais comum: o município não aderiu ao emissor nacional "
        "(aderente_emissor_nacional = 0), caso em que a emissão precisa ir pela "
        "integração MUNICIPAL, não pela SEFIN. Confira também se o código de "
        "tributação é o que a prefeitura exige para este serviço."
    ),
    "E0008": (
        "a data de emissão (dhEmi) ficou à frente do relógio da SEFIN. A SEFIN "
        "compara o horário literal da DPS com o horário local dela; envie dhEmi "
        "com o relógio já decorrido, não no futuro."
    ),
    "E0314": (
        "o código de tributação municipal informado não existe ou não está "
        "administrado pelo município de incidência na competência da DPS. "
        "Confirme a parametrização municipal vigente; a regra prevê exceção para MEI."
    ),
    "E0330": (
        "a DPS indica exportação de serviço e exige o grupo de comércio exterior. "
        "Confira se há país estrangeiro no endereço do tomador ou intermediário, "
        "no país de prestação ou se a incidência do ISS foi informada como exportação."
    ),
    "E0237": (
        "o tomador precisa ter endereço nacional para esta retenção do ISS. "
        "Informe o endereço, salvo quando o próprio tomador emitir a DPS (`tpEmit=2`)."
    ),
    "E0714": (
        "a SEFIN não conseguiu validar a assinatura XMLDSig. Causas confirmadas: "
        "(1) KeyInfo com a cadeia inteira — a SEFIN aceita só o certificado folha; "
        '(2) XML sem a declaração `<?xml version="1.0" encoding="UTF-8"?>`; '
        "(3) C14N diferente de xml-exc-c14n#WithComments."
    ),
    "E1229": (
        "o XML foi enviado sem declarar UTF-8 de forma reconhecível. A declaração "
        'precisa estar presente e usar aspas duplas: encoding="UTF-8".'
    ),
    "E2404": "não existe NFS-e para o identificador de DPS informado.",
    "E2401": "chave de acesso não encontrada na base nacional.",
}

#: Regras que dependem de cadastro ou de parametrização que só o Sistema Nacional tem (CNC, cadastro CNPJ/CPF,
#: Simples Nacional, convênio e parâmetros do município). O motor **não** as decide localmente: decidir sem o
#: cadastro seria recusar o que a SEFIN aceitaria ou aceitar o que ela recusa. A recusa volta da SEFIN com o código;
#: aqui ficam a mensagem oficial (coluna "MSG. ERRO" do Anexo I v1.02, aba "RN DPS_NFS-e 1.02", ou do Anexo II
#: v1.02, aba "RN EVENTO_PED.REG.EVENTO", com a linha da planilha) e a orientação do que conferir.
REGRAS_REMOTAS: dict[str, tuple[str, str]] = {
    # Anexo I v1.02, linha 170.
    "E0025": (
        "A data de competência informada na DPS deve ser igual ou posterior à data autorizasção de uso do "
        "emissores, registrada no CNC do município correspondente ao município emissor da DPS (cLocEmi) para o "
        "contribuinte.",
        "a competência é anterior à autorização de uso dos emissores nacionais registrada no CNC do município "
        "emissor. Confira a data de autorização no Painel do Contribuinte/CNC; a emissão só vale a partir da maior "
        "data entre a autorização individual e a vigência do convênio.",
    ),
    # Anexo I v1.02, linha 179.
    "E0041": (
        "O município emissor não corresponde ao município do emitente MEI ou ME/EPP no CNPJ.",
        "para MEI e ME/EPP emitindo como prestador, o município emissor (cLocEmi) tem de ser o do endereço do "
        "CNPJ na Receita Federal. Confira o município da configuração fiscal contra o cartão CNPJ.",
    ),
    # Anexo I v1.02, linha 221.
    "E0116": (
        "A IM deve ser informada para o emitente prestador do serviço na DPS, conforme informações complementares "
        "registradas no CNC NFS-e do município emissor informado na DPS.",
        "o município emissor tem registro complementar do contribuinte no CNC: informe a inscrição municipal "
        "registrada lá (`emitente.IM` no pedido do `/v2`; nos outros, `inscricao_municipal` da configuração fiscal).",
    ),
    # Anexo I v1.02, linha 222.
    "E0119": (
        "IM do emitente prestador não está autorizado a emitir NFS-e, conforme informações complementares "
        "registradas no CNC NFS-e do município emissor informado na DPS.",
        "a inscrição municipal informada não está autorizada a emitir no CNC do município emissor. Confira a "
        "situação da inscrição com a prefeitura.",
    ),
    # Anexo I v1.02, linha 247.
    "E0160": (
        "No mês de competência da NFS-e, a opção de situação perante o Simples Nacional, do prestador, informada na "
        "DPS não está de acordo com o cadastro Simples Nacional.",
        "o regime informado (`opSimpNac` do pedido, ou o da configuração fiscal naquela data) diverge do cadastro do "
        "Simples Nacional na competência. Confira a situação no Portal do Simples e ajuste a configuração.",
    ),
    # Anexo I v1.02, linha 261.
    "E0190": (
        "CNPJ do tomador não encontrado no cadastro CNPJ.",
        "o CNPJ do tomador não existe no cadastro da Receita na competência. Confira o documento do tomador.",
    ),
    # Anexo I v1.02, linha 267.
    "E0207": (
        "CPF do tomador não encontrado no cadastro CPF.",
        "o CPF do tomador não existe no cadastro da Receita na competência. Confira o documento do tomador.",
    ),
    # Anexo I v1.02, linha 373.
    "E0310": (
        "O código de tributação nacional informado não existe conforme a lista de serviços nacional do Sistema "
        "Nacional NFS-e.",
        "o cTribNac não está na lista de serviços nacional vigente. A lista versionada no projeto (Anexo I, aba "
        "MUN.INCID_INFO.SERV_ISSQN) termina em 99.01.01 e não traz os códigos 99.02 a 99.05 que o próprio Anexo I "
        "cita: por isso a conferência é da SEFIN. Confira o código na lista nacional publicada.",
    ),
    # Anexo I v1.02, linha 531.
    "E0540": (
        "Não há incidência do ISSQN (tribISSQN = 4) pois a parametrização do muncípio de incidência do ISSQN "
        "indica que o código de serviço prestado, informado na DPS, não é incidente neste município.",
        "o município de incidência parametrizou o serviço como não incidente: a DPS precisa de tribISSQN = 4. "
        "Confira a parametrização municipal do código de serviço.",
    ),
    # Anexo I v1.02, linha 165.
    "E0016": (
        "A data de competência deve ser igual ou posterior à data de ativação do convênio do município emissor "
        "informado na DPS, exceto quando o emitente for MEI (opSimpNac = 2) ou ME/EPP (opSimpNac = 3) na data de "
        "competëncia informada.",
        "a competência é anterior à ativação do convênio do município emissor. A regra só dispensa MEI e ME/EPP "
        "quando o cTribNac é 99.02.01, 99.03.01 a 99.03.05, 99.04.01 ou 99.05.01.",
    ),
    # Anexo I v1.02, linha 166.
    "E1270": (
        "A data de competência deve ser igual ou posterior à data de ativação do convênio do município emissor "
        "informado na DPS.",
        "a competência é anterior à ativação do convênio do município emissor, ou o convênio não está ativo. Confira "
        "`data_competencia` e a data de ativação do convênio.",
    ),
    # Anexo I v1.02, linha 167.
    "E0018": (
        "A data de competência informada na DPS deve ser igual ou posterior à data de inscrição do CNPJ do emitente "
        "no cadastro CNPJ.",
        "a competência é anterior à abertura do CNPJ do prestador. Confira `data_competencia` contra o cartão CNPJ.",
    ),
    # Anexo I v1.02, linha 168.
    "E0020": (
        "A data de competência informada na DPS deve ser igual ou posterior à data de inscrição do CPF do emitente "
        "no cadastro CPF.",
        "a competência é anterior à inscrição do CPF do prestador. Confira `data_competencia`.",
    ),
    # Anexo I v1.02, linha 169.
    "E0023": (
        "A data de competência informada na DPS deve ser igual ou posterior à data do indicador municipal, registrada "
        "no CNC do município correspondente ao município emissor da DPS (cLocEmi).",
        "a competência é anterior ao registro do contribuinte no CNC do município emissor. Confira "
        "`data_competencia` e o cadastro com a prefeitura.",
    ),
    # Anexo I v1.02, linha 608. Não é recusa local: a FAQ NFS-e v1.5, assunto 15.1, diz que até 31/12/2026 a falta do
    # grupo não rejeita o documento, e a data de obrigatoriedade varia com o serviço e o regime.
    "E0855": (
        "É obrigatório declarar informações de IBS/CBS quando a data de competência for igual ou posterior a "
        "01/10/2026.",
        "informe o grupo IBS/CBS na configuração fiscal (`c_ind_op` e `c_class_trib`).",
    ),
    # Anexo I v1.02, linha 176.
    "E0037": (
        "O código do município emissor informado na DPS é inexistente no cadastro de convênio municipal do sistema "
        "nacional.",
        "o município emissor não tem convênio com o Sistema Nacional. A regra só dispensa MEI e ME/EPP quando o "
        "cTribNac é 99.02.01, 99.03.01 a 99.03.05, 99.04.01 ou 99.05.01.",
    ),
    # Anexo I v1.02, linha 177.
    "E0038": (
        'A situação do convênio do município emissor informado na DPS deve ser "ATIVO" no cadastro de convênio '
        "municipal do sistema nacional.",
        "o convênio do município emissor não está ativo. A regra só dispensa MEI e ME/EPP quando o cTribNac é "
        "99.02.01, 99.03.01 a 99.03.05, 99.04.01 ou 99.05.01.",
    ),
    # Anexo II v1.02, linha 33.
    "E0822": (
        "O prazo para o cancelamento da NFS-e expirou, conforme parametrização do município emissor da NFS-e.",
        "o prazo de cancelamento é parametrizado por cada município emissor e não está no Anexo II. Passado o "
        "prazo, o caminho é a solicitação de análise fiscal (evento 101103) ou a substituição.",
    ),
    # Anexo II v1.02, linha 34.
    "E0823": (
        "Valor da NFS-e a ser cancelada acima do permitido, conforme parametrização do município emissor da NFS-e.",
        "o município emissor limita o valor da NFS-e que pode ser cancelada pelo emitente; acima dele, peça a "
        "análise fiscal (evento 101103).",
    ),
    # Anexo II v1.02, linha 35.
    "E0824": (
        "NFS-e sem indentificação do tomador do serviço e emitida pelo prestador de serviço não pode ser cancelada, "
        "conforme parametrização do município emissor da NFS-e.",
        "o município emissor não permite cancelar NFS-e do prestador sem tomador identificado; peça a análise "
        "fiscal (evento 101103) ou consulte a prefeitura.",
    ),
    # Anexo II v1.02, linha 36.
    "E0827": (
        "Não é permitido realizar um Evento de Cancelamento para NFS-e que possua Evento de Tributos Recolhidos "
        "vinculado, conforme parametrização do município de incidência do ISSQN da NFS-e.",
        "o município de incidência registrou tributo recolhido para esta NFS-e; o cancelamento depende da "
        "prefeitura.",
    ),
    # Anexo I v1.02, linha 285.
    "E0239": (
        "O tomador/adquirente de serviço dever ser obrigatoriamente identificado por CNPJ ou CPF e "
        "seu endereço nacional informado, se houver tributação do IBS/CBS e a incidência ocorrer no "
        "município do seu endereço no Brasil.",
        "há tributação do IBS/CBS e a incidência é no município do endereço do tomador: informe "
        "`toma` com CNPJ ou CPF e endereço nacional.",
    ),
    # Anexo I v1.02, linha 286.
    "E0243": (
        "O tomador/adquirente de serviço deve ser obrigatoriamente identificado por CNPJ ou CPF e seu"
        " endereço nacional informado, se houver tributação do IBS/CBS, a incidência ocorrer no "
        "município do seu endereço no Brasil e houver a informação de que o destinatário é o próprio "
        "adquirente (indDest = 0).",
        "há tributação do IBS/CBS e a incidência é no município do endereço do tomador, que é o "
        "destinatário (`indDest` 0): informe `toma` com CNPJ ou CPF e endereço nacional.",
    ),
    # Anexo I v1.02, linha 313.
    "E0919": (
        "O destinatário de serviço deve ser obrigatoriamente identificado e seu endereço nacional "
        "informado, se houver tributação o município de incidência do IBS/CBS ocorrer no município do"
        " endereço do destinatário de serviço e houver a informação de que o destinatário não é o "
        "próprio tomador/adquirente (indDest = 1).",
        "há tributação do IBS/CBS e a incidência é no município do endereço do destinatário "
        "(`indDest` 1): informe `dest` identificado e com endereço nacional.",
    ),
    # Anexo I v1.02, linha 449.
    "E0425": (
        "O valor do serviço deve ser maior ou igual ao somatório dos valores informados pque compõem "
        "a BC do IBS/CBS.",
        "os valores que compõem a base do IBS/CBS, calculados pela SEFIN, passam de `vServ`. Confira "
        "descontos, deduções e reembolsos.",
    ),
    # Anexo I v1.02, linha 453.
    "E0433": (
        "Para locações (subitem 99.03), o valor do serviço deve ser igual ao valor total da operação "
        "multiplicado pelo percentual de copropriedade.",
        "locação do subitem 99.03: `vServ` é o valor total da operação vezes o percentual de "
        "copropriedade. O Anexo I não diz o arredondamento.",
    ),
    # Anexo I v1.02, linha 457.
    "E0434": (
        "Para locações (subitem 99.03), o valor do desconto incondicionado deve ser igual ao valor "
        "total do desconto incondicionado multiplicado pelo percentual de copropriedade.",
        "locação do subitem 99.03: `vDescIncond` é o desconto total vezes o percentual de "
        "copropriedade. O Anexo I não diz o arredondamento.",
    ),
    # Anexo I v1.02, linha 460.
    "E0443": (
        "Para locações (subitem 99.03), o valor do desconto condicionado deve ser igual ao valor "
        "total do desconto condicionado multiplicado pelo percentual de copropriedade.",
        "locação do subitem 99.03: `vDescCond` é o desconto total vezes o percentual de "
        "copropriedade. O Anexo I não diz o arredondamento.",
    ),
    # Anexo I v1.02, linha 544.
    "E0541": (
        "Não existe o código de identificação do benefício municipal informado na DPS para o "
        "municipío de incidência do ISSQN.",
        "o benefício municipal (`BM.nBM`) não existe no município de incidência do serviço. Confira o"
        " número no Painel Municipal.",
    ),
    # Anexo I v1.02, linha 563.
    "E0655": (
        "Não é permitido ocorrer retenção do ISSQN (tpRetISSQN = 2 ou 3), ou seja, o ISSQN deve ser "
        'obrigatoriamente "Não Retido (tpRetISSQN = 1), quando não houver regras para retencão do '
        "ISSQN parametrizadas no município de incidência, as informações declaradas na DPS não "
        "corresponderem a uma ou mais regras parametrizadas neste mesmo município e o "
        "tomador/adquirente ou intermediário do serviço for identificado por um CPF.",
        "sem regra de retenção do município, o ISSQN não é retido quando o tomador ou o intermediário"
        " é pessoa física: use tpRetISSQN = 1.",
    ),
    # Anexo I v1.02, linha 570.
    "E0617": (
        "Não é permitido informar alíquota quando o prestador de serviço não é optante do simples "
        "nacional (opSimpNac = 1) na data de competência informada na DPS, com o município de "
        'incidência do ISSQN com situação "ATIVO" no Sistema Nacional NFS-e.',
        "o município de incidência tem convênio ativo: a alíquota é a dele, e a DPS do não optante "
        "sai sem `pAliq`.",
    ),
    # Anexo I v1.02, linha 571.
    "E0619": (
        "É obrigatório informar alíquota quando o prestador de serviço não é optante do simples "
        "nacional (opSimpNac = 1) na data de competência informada na DPS, o município de incidência "
        'do ISSQN não está com situação "ATIVO" no Sistema Nacional NFS-e e não haja algum regime '
        "especial de tributaçao para o prestador.",
        "o município de incidência não tem convênio ativo: a DPS do não optante precisa de `pAliq`, a"
        " alíquota da lei do município.",
    ),
    # Anexo I v1.02, linha 576.
    "E0635": (
        "Não é permitido informar alíquota quando o convênio do município de incidência do ISSQN está"
        " ativo na data de competência informada na DPS, para o prestador de serviço ME/EPP "
        "(opSimpNac = 3) com a apuração do ISSQN fora do Simples Nacional, ou seja, pela alíquota do "
        "município para o serviço prestado (regApTribSN = 2 ou 3).",
        "o município de incidência tem convênio ativo: a DPS de ME/EPP que apura o ISSQN fora do "
        "Simples sai sem `pAliq`.",
    ),
    # Anexo I v1.02, linha 577.
    "E0640": (
        "É obrigatório informar alíquota quando o prestador de serviço ME/EPP (opSimpNac = 3) na data"
        " de competência informada na DPS, com apuração do ISSQN fora do Simples Nacional "
        "(regApTribISSQN = 2 ou 3), ou seja, pela alíquota do município para o serviço prestado, cujo"
        ' município de incidência não esteja "Ativo" no Sistema Nacional NFS-e.',
        "o município de incidência não tem convênio ativo: a DPS de ME/EPP que apura o ISSQN fora do "
        "Simples precisa de `pAliq`.",
    ),
    # Anexo I v1.02, linha 578.
    "E0641": (
        "É obrigatorio o preenchimento do campo pAliq quando ocorrer as condições abaixo simultaneamente: 1) O emitente "
        "da DPS é o Tomador/Adquirente ou Intermediário do serviço (tpEmit = 2 ou 3); 2) o convênio do município de "
        'incidência do ISSQN (município de incidência = município Emissor) não está "Ativo" na data de competência '
        "informada na DPS.",
        "na importação de serviço, o município sem convênio ativo exige a alíquota do ISSQN: informe `pAliq`.",
    ),
    # Anexo I v1.02, linha 610.
    "E0859": (
        "Não é permitido informar cIndOp quando houver indicação de não tributação IBS/CBS conforme "
        "consulta à calculadora IBS/CBS, segundo tabela CST.",
        "a classificação tributária informada não tem tributação do IBS/CBS: tire o `cIndOp` ou "
        "confira o `cClassTrib`.",
    ),
    # Anexo I v1.02, linha 611.
    "E0860": (
        "É obrigatório informar cIndOp quando houver indicação de tributação IBS/CBS, conforme "
        "consulta à calculadora IBS/CBS.",
        "a classificação tributária informada tem tributação do IBS/CBS: informe o `cIndOp` do Anexo "
        "VII.",
    ),
    # Anexo I v1.02, linha 405.
    "E0373": (
        "Código CIB inválido.",
        "o CIB da obra (`cCIB`) tem 7 caracteres e um dígito verificador, e o Sistema Nacional não reconheceu este. "
        "Confira o código no Cadastro Imobiliário Brasileiro ou identifique a obra pelo `cObra` ou pelo endereço.",
    ),
    # Anexo I v1.02, linha 407.
    "E0380": (
        "Informe um CEP correspondente ao município do local da prestação do serviço informado nesta DPS para "
        "indicar corretamente o endereço da obra.",
        "o CEP da obra é de outro município: confira o CEP e o município da prestação (`cLocPrestacao`).",
    ),
    # Anexo I v1.02, linha 428.
    "E0398": (
        "Informe um CEP correspondente ao município do local da prestação do serviço informado nesta DPS para "
        "indicar corretamente o endereço da atividade ou evento. Exceto se o código do município da localidade do "
        "evento (NFSe/infNFSe/DPS/infDPS/serv/atvEvento/cMun) for informado, então o CEP deve pertencer a este "
        "município informado no grupo Atividade/Evento.",
        "o CEP do evento é de outro município: confira o CEP com o município do evento (`atvEvento/cMun`) ou, sem "
        "ele, com o da prestação (`cLocPrestacao`).",
    ),
    # Anexo I v1.02, linha 635.
    "E0933": (
        "Código CIB inválido.",
        "o CIB do imóvel (`cCIB`) tem 7 caracteres e um dígito verificador, e o Sistema Nacional não reconheceu este. "
        "Confira o código no Cadastro Imobiliário Brasileiro ou informe o endereço da unidade.",
    ),
    # Anexo II v1.02, linha 40.
    "E0840": (
        "O Sistema Nacional NFS-e não pode recepecionar o EVENTO DE CANCELAMENTO DE NFS-e pois, o evento de "
        "<nome_evento_vinculado_a_NFS-e> já está vinculado à NFS-e indicada no evento enviado, impedindo sua "
        "recepção.",
        "outro evento já vinculado à NFS-e impede o cancelamento (aba RN EVENTOSxEVENTOS do Anexo II): "
        "cancelamento, substituição, análise fiscal, confirmação ou cancelamento por ofício. Consulte os eventos "
        "da nota antes de pedir de novo.",
    ),
}

#: O lugar que o Anexo II reserva na E0840 para o nome do evento; o Sistema Nacional o preenche na resposta dele.
_MARCADOR_EVENTO = "<nome_evento_vinculado_a_NFS-e>"

ORIENTACAO_POR_CODIGO.update({codigo: dica for codigo, (_, dica) in REGRAS_REMOTAS.items()})


def mensagem_oficial(codigo: str | None, *, evento: str = "outro evento") -> str | None:
    """Texto da coluna "MSG. ERRO" do Anexo I/II v1.02 para os códigos de `REGRAS_REMOTAS`, quando conhecido.

    `evento` entra no lugar do marcador da E0840: o marcador cru nunca sai daqui.
    """
    if not codigo:
        return None
    regra = REGRAS_REMOTAS.get(codigo.strip().upper())
    return regra[0].replace(_MARCADOR_EVENTO, evento) if regra else None


def orientacao(codigo: str | None) -> str | None:
    """Dica acionável para um código de erro, quando conhecida."""
    if not codigo:
        return None
    return ORIENTACAO_POR_CODIGO.get(codigo.strip().upper())


def _resumir(texto: str) -> str:
    """Colapsa espaços e trunca, marcando o corte.

    Uma página de erro HTML de 3 KB não é "mensagem da SEFIN": é ruído que
    esconde o código real e polui o registro do documento.
    """
    limpo = " ".join(texto.split())
    if limpo.startswith("<"):
        return "resposta HTML do servidor (sem mensagem estruturada)"
    if len(limpo) <= LIMITE_MENSAGEM:
        return limpo
    return limpo[:LIMITE_MENSAGEM].rstrip() + "…"


def _achatar(valor: Any) -> str | None:
    """Texto de um valor que pode vir como str, número, dict ou lista."""
    if valor is None:
        return None
    if isinstance(valor, str):
        return _resumir(valor) or None
    if isinstance(valor, (int, float)):
        return str(valor)
    if isinstance(valor, dict):
        for chave in ("descricao", "mensagem", "message", "detail", "texto"):
            if chave in valor:
                return _achatar(valor[chave])
        return json.dumps(valor, ensure_ascii=False)
    if isinstance(valor, list):
        partes = [p for p in (_achatar(v) for v in valor) if p]
        return "; ".join(partes) or None
    return str(valor)


def _uma_mensagem(item: Any) -> MensagemSefin | None:
    if isinstance(item, str):
        texto = item.strip()
        return MensagemSefin(None, texto) if texto else None
    if not isinstance(item, dict):
        # Nome próprio: `texto` já foi estreitado para `str` no ramo acima.
        solto = _achatar(item)
        return MensagemSefin(None, solto) if solto else None

    minusculo = {str(k).lower(): v for k, v in item.items()}
    codigo = _achatar(
        minusculo.get("codigo")
        or minusculo.get("code")
        or minusculo.get("cstat")
        or minusculo.get("id")
    )
    descricao = _achatar(
        minusculo.get("descricao")
        or minusculo.get("mensagem")
        or minusculo.get("message")
        or minusculo.get("detail")
        or minusculo.get("texto")
        or minusculo.get("razao")
    )
    complemento = _achatar(
        minusculo.get("complemento") or minusculo.get("correcao") or minusculo.get("dica")
    )
    if descricao is None and codigo is None:
        return None
    return MensagemSefin(codigo, descricao or "(sem descrição)", complemento)


def extrair_mensagens(payload: Any) -> list[MensagemSefin]:
    """Extrai mensagens de qualquer formato conhecido de resposta.

    Ordem de tentativa: lista em `erros`/`erro`/`mensagens`, objeto único, string
    solta. Devolve lista vazia se não houver mensagem reconhecível — quem chama
    decide o que fazer com isso.
    """
    if payload is None:
        return []
    if isinstance(payload, list):
        achadas = [_uma_mensagem(item) for item in payload]
        return [m for m in achadas if m is not None]
    if isinstance(payload, str):
        return [MensagemSefin(None, payload.strip())] if payload.strip() else []
    if not isinstance(payload, dict):
        texto = _achatar(payload)
        return [MensagemSefin(None, texto)] if texto else []

    minusculo = {str(k).lower(): v for k, v in payload.items()}
    for chave in ("erros", "erro", "errors", "mensagens", "message"):
        if chave in minusculo and minusculo[chave] is not None:
            valor = minusculo[chave]
            if isinstance(valor, list):
                achadas = [_uma_mensagem(item) for item in valor]
                filtradas = [m for m in achadas if m is not None]
                if filtradas:
                    return filtradas
            elif isinstance(valor, dict):
                mensagem = _uma_mensagem(valor)
                if mensagem is not None:
                    return [mensagem]
            elif isinstance(valor, str) and valor.strip():
                return [MensagemSefin(None, valor.strip())]

    direta = _uma_mensagem(payload)
    return [direta] if direta is not None else []


def extrair_alertas(payload: Any) -> list[MensagemSefin]:
    """Mensagens de alerta (não bloqueiam a emissão)."""
    if not isinstance(payload, dict):
        return []
    minusculo = {str(k).lower(): v for k, v in payload.items()}
    valor = minusculo.get("alertas") or minusculo.get("avisos")
    if isinstance(valor, list):
        achadas = [_uma_mensagem(item) for item in valor]
        return [m for m in achadas if m is not None]
    if isinstance(valor, dict):
        mensagem = _uma_mensagem(valor)
        return [mensagem] if mensagem else []
    return []


def extrair_cstat(xml_nfse: bytes | str | None) -> str | None:
    """Lê `cStat` da NFS-e autorizada (`100` = autorizada).

    Por que isto existe: até 2026-11-27 o documento guardava o XML autorizado mas **não** o código de
    status — medido no banco de desenvolvimento, `codigo_status` era `NULL` inclusive na NFS-e real
    autorizada cujo XML traz `cStat=100`. O código existia apenas dentro do blob, então perguntar
    "esta nota está autorizada?" exigia abrir e interpretar o XML.

    `nProt` **não** entra aqui: a NFS-e Nacional não emite número de protocolo como a NF-e; a evidência
    de autorização é `cStat` + `dhProc` + `nDFSe` no XML (§78). Inventar protocolo seria pior que
    deixá-lo nulo.

    Nunca levanta: XML inesperado devolve `None`, e a emissão segue (o XML guardado continua sendo a
    prova; este campo é índice, não fonte de verdade).
    """
    if not xml_nfse:
        return None
    try:
        from app.core import xml_seguro

        dados = xml_nfse.encode("utf-8") if isinstance(xml_nfse, str) else xml_nfse
        raiz = xml_seguro.ler_xml_externo(dados)
    except Exception:
        return None
    # Namespace default da NFS-e não tem prefixo: `{*}` casa o nome local em qualquer namespace.
    for elemento in raiz.iter("{*}cStat"):
        if elemento.text:
            return elemento.text.strip()[:10]
    return None
