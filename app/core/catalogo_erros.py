"""Catálogo estável de erros de cliente — o que o ERP precisa para decidir a próxima ação.

O DZ23 precisa distinguir duas coisas: **"não chame de novo"** (capacidade não existe, escopo faltando,
documento não suportado) e **"tente de novo"** (timeout, 5xx, pré-condição transitória). Status HTTP
sozinho não responde isso; o corpo responde, e é por isso que cada erro carrega um `codigo` estável.

Contrato do corpo (RFC 7807 + três campos nossos):

- `codigo` — identificador estável, em caixa alta. É o que o cliente compara; nunca a mensagem.
- `detail` — mensagem em português do Brasil, legível por quem opera o ERP.
- `proxima_acao` — o que fazer sem abrir o código. Existe porque "erro 422" não ajuda o suporte.
- `retryable` — `false` significa "não insista"; `true` significa "pode tentar de novo".

**Regra de honestidade desta tabela:** só entra código para caminho que existe de verdade. Capacidade sem
rota não vira rota por causa do catálogo — ela fica registrada como pendência na matriz de capacidades. Criar
endpoint de emissão para "ter o erro" seria pior que não ter o erro.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from app.core.errors import BASE_URI, OrigemErro, Problema
from app.core.modelos_producao import MODELOS_HABILITAVEIS


class CodigoErro(StrEnum):
    """Códigos estáveis. Renomear qualquer um deles é quebra de contrato com o ERP."""

    #: A chave não tem o escopo exigido pelo método (`leitura` ou `emissao`).
    ESCOPO_INSUFICIENTE = "ESCOPO_INSUFICIENTE"
    #: O tenant não tem certificado A1 ativo — nada que exija assinatura pode seguir.
    CERTIFICADO_AUSENTE = "CERTIFICADO_AUSENTE"
    #: NFC-e com QR Code v2 sem CSC/`idToken` da UF e do ambiente no cofre (ONB-080): nada foi numerado.
    CSC_AUSENTE = "CSC_AUSENTE"
    #: CT-e, CT-e Simplificado ou MDF-e que exige o RNTRC do emitente, sem ele no pedido nem no cofre (ONB-073/080).
    RNTRC_AUSENTE = "RNTRC_AUSENTE"
    #: CT-e OS cujo modal exige o TAF ou o registro estadual, sem ele no pedido nem no cofre (ONB-073).
    TAF_AUSENTE = "TAF_AUSENTE"
    #: O certificado ativo está fora da validade declarada.
    CERTIFICADO_VENCIDO = "CERTIFICADO_VENCIDO"
    #: O A1 não sobe até uma raiz ICP-Brasil confiável, um elo está fora da validade, o uso da chave não serve, o
    #: CNPJ não está no campo ICP-Brasil ou a chave privada não é do certificado (ADR 0040).
    CERTIFICADO_CADEIA_INVALIDA = "CERTIFICADO_CADEIA_INVALIDA"
    #: O A1 ou uma AC da cadeia consta na LCR do emissor (ADR 0040).
    CERTIFICADO_REVOGADO = "CERTIFICADO_REVOGADO"
    #: Mais de um certificado A1 ativo para o tenant: assinar ou conectar com um deles seria escolher às cegas.
    CERTIFICADO_AMBIGUO = "CERTIFICADO_AMBIGUO"
    #: Município sem aderência ao padrão nacional da NFS-e — o emissor nacional não o atende.
    MUNICIPIO_NAO_ADERENTE = "MUNICIPIO_NAO_ADERENTE"
    #: O município emite por sistema próprio e o motor não tem driver para ele (contrato v2).
    MUNICIPIO_SEM_DRIVER = "MUNICIPIO_SEM_DRIVER"
    #: O município exige credencial de webservice e o tenant não tem uma ativa e completa (contrato v2).
    CREDENCIAL_MUNICIPAL_AUSENTE = "CREDENCIAL_MUNICIPAL_AUSENTE"
    #: Corpo da requisição acima do teto da rota (ONB-074).
    CORPO_GRANDE_DEMAIS = "CORPO_GRANDE_DEMAIS"
    #: NFC-e (`mod=65`) não é gerada: falta CSC, QR Code e contingência da UF.
    NFCE_NAO_SUPORTADA = "NFCE_NAO_SUPORTADA"
    #: O tenant passou da cota de emissão na janela; `Retry-After` diz quando tentar de novo.
    COTA_EXCEDIDA = "COTA_EXCEDIDA"
    #: O storage do limitador falhou e a política é falhar fechada: sem contar, não emite.
    LIMITADOR_INDISPONIVEL = "LIMITADOR_INDISPONIVEL"
    #: O registro à parte da trilha (uso do certificado, revogação indeterminada) não pôde ser gravado.
    TRILHA_INDISPONIVEL = "TRILHA_INDISPONIVEL"
    #: As vagas de geração de PDF estão tomadas (`app.danfe.fora_do_laco`). O documento não muda.
    GERADOR_DE_PDF_OCUPADO = "GERADOR_DE_PDF_OCUPADO"
    #: As vagas de decodificação de logotipo estão tomadas (`app.api.v1.logos`). Nada muda.
    LOGO_OCUPADO = "LOGO_OCUPADO"
    #: As vagas do cálculo de pedido grande estão tomadas (`app.contrato_v2.calculo_fora_do_laco`).
    CALCULO_OCUPADO = "CALCULO_OCUPADO"
    #: NF-e com grupo IBS/CBS pedida sem PL oficial de vigência em `sources/`.
    NFE_REFORMA_SEM_FONTE = "NFE_REFORMA_SEM_FONTE"
    #: Pedido de transmissão de NF-e/CT-e/MDF-e: estes documentos geram e assinam, não transmitem.
    TRANSMISSAO_NAO_DISPONIVEL = "TRANSMISSAO_NAO_DISPONIVEL"
    #: Retorno fiscal sintético bloqueado fora do ambiente de teste/homologação controlado.
    SIMULACAO_FISCAL_DESABILITADA = "SIMULACAO_FISCAL_DESABILITADA"
    #: O documento foi emitido em simulação: a operação pedida só existe num autorizador, que não o conhece.
    DOCUMENTO_DE_SIMULACAO = "DOCUMENTO_DE_SIMULACAO"
    #: Procuração / certificado de terceiro — bloqueado pelo ADR 0005 (o modelo não guarda CNPJ do
    #: emitente separado do certificado).
    REPRESENTACAO_BLOQUEADA = "REPRESENTACAO_BLOQUEADA"
    #: Contingência (SVC/EPEC/offline) pedida sem fonte oficial vigente por documento.
    CONTINGENCIA_NAO_SUPORTADA = "CONTINGENCIA_NAO_SUPORTADA"
    #: Pedido com dado inválido, de qualquer documento (item sem NCM, desconto negativo, endereço incompleto).
    PEDIDO_INVALIDO = "PEDIDO_INVALIDO"
    #: Outra requisição com a mesma chave de idempotência está em andamento (trava ocupada).
    IDEMPOTENCIA_EM_ANDAMENTO = "IDEMPOTENCIA_EM_ANDAMENTO"
    #: A chave consultada não pertence a documento deste tenant (isolamento, não 500).
    DOCUMENTO_NAO_ENCONTRADO = "DOCUMENTO_NAO_ENCONTRADO"
    #: Já existe uma intenção de cancelamento NFC-e para a chave com justificativa diferente.
    CANCELAMENTO_NFCE_CONFLITO = "CANCELAMENTO_NFCE_CONFLITO"
    #: Autorizador não respondeu (timeout, conexão recusada, 5xx). Transitório: retentar com a MESMA chave.
    AUTORIZADOR_INACESSIVEL = "AUTORIZADOR_INACESSIVEL"
    #: Prévia do Simples com combinação sem regra implementada (teto, fator R, sublimite, sublimite excedido, ST,
    #: monofásico, 6ª faixa e ISS > teto de 2027 em diante). O campo `motivo` diz qual; `fonte_faltante`, o que falta.
    SIMPLES_NAO_SUPORTADO = "SIMPLES_NAO_SUPORTADO"
    #: Operação que a NT não prevê para emitente pessoa física (inutilização, EPEC, SVC); `fonte` cita o item.
    EMITENTE_CPF_NAO_SUPORTADO = "EMITENTE_CPF_NAO_SUPORTADO"
    #: Emitente CPF sem cadastro no tenant para a série (`PUT /v1/me/produtores-rurais/{serie}`).
    EMITENTE_CPF_NAO_CADASTRADO = "EMITENTE_CPF_NAO_CADASTRADO"
    #: Série do produtor rural já numerada: trocar o CPF, a UF ou a IE (ou apagar) daria a sequência a outro dono.
    SERIE_DO_PRODUTOR_EM_USO = "SERIE_DO_PRODUTOR_EM_USO"
    #: Certificado ativo que não é o e-CPF do emitente (NT 2018.001 v1.10, F03A, rejeição 227).
    CERTIFICADO_CPF_DIVERGENTE = "CERTIFICADO_CPF_DIVERGENTE"
    #: Prévia do Simples para competência sem tabela carregada (antes de 2018-01 ou a partir da LC 214/2025).
    SIMPLES_SEM_TABELA_VIGENTE = "SIMPLES_SEM_TABELA_VIGENTE"
    #: Célula do Simples em que a lei complementar e a resolução do CGSN trazem números diferentes (hoje: Anexo I, 6ª
    #: faixa, de 2029 em diante). `fonte_faltante` nomeia as duas fontes e os dois valores.
    SIMPLES_DIVERGENCIA_DE_FONTES = "SIMPLES_DIVERGENCIA_DE_FONTES"
    #: Cálculo por regime pedido para um regime que ele não cobre (Simples Nacional: prévia do DAS; MEI: valor
    #: fixo). O campo `motivo` diz qual; `fonte_faltante`, o que falta para cobrir.
    TRIBUTO_NAO_SUPORTADO = "TRIBUTO_NAO_SUPORTADO"
    #: Simulação IBS/CBS para ano sem alíquota de referência na calculadora oficial (hoje, tudo fora de
    #: 2026) e sem alíquota informada.
    ALIQUOTA_REFERENCIA_AUSENTE = "ALIQUOTA_REFERENCIA_AUSENTE"
    #: Apuração com fatura de município sem alíquota de ISS configurada: o ISS (e o IBS/CBS, que o tem na base) é
    #: indeterminado. Aparece em `pendencias` da apuração, por fatura.
    ALIQUOTA_ISS_AUSENTE = "ALIQUOTA_ISS_AUSENTE"
    #: O motor de IBS/CBS recusou a entrada de uma fatura (valor de serviço não positivo, base negativa, alíquota fora de 0..1,
    #: só uma das duas alíquotas). Aparece em `pendencias` da apuração, por fatura.
    CALCULO_TRIBUTARIO_INVALIDO = "CALCULO_TRIBUTARIO_INVALIDO"
    ISS_NAO_APURADO = "ISS_NAO_APURADO"
    #: Guia pedida para apuração pendente (fatura cujo IBS/CBS não foi calculado); `pendencias` diz quais.
    APURACAO_PENDENTE = "APURACAO_PENDENTE"
    #: Alíquota de IBS/CBS informada para ano que tem referência oficial: a tabela oficial vence e não é sobreposta.
    ALIQUOTA_REFERENCIA_OFICIAL_VIGENTE = "ALIQUOTA_REFERENCIA_OFICIAL_VIGENTE"
    #: O tenant não tem alíquota de IBS/CBS informada para o ano consultado ou removido.
    ALIQUOTA_INFORMADA_NAO_ENCONTRADA = "ALIQUOTA_INFORMADA_NAO_ENCONTRADA"
    #: O autorizador acusou duplicidade numa sequência de evento que este sistema não tem como provar que é sua.
    EVENTO_SEQUENCIA_EM_USO = "EVENTO_SEQUENCIA_EM_USO"
    #: Contrato v2 (ONB-080).
    IDEMPOTENCIA_CONFLITO = "IDEMPOTENCIA_CONFLITO"
    IDEMPOTENCIA_CABECALHO_DIVERGENTE = "IDEMPOTENCIA_CABECALHO_DIVERGENTE"
    TENTATIVA_ANTERIOR_NAO_FINAL = "TENTATIVA_ANTERIOR_NAO_FINAL"
    TOTAL_DIVERGENTE = "TOTAL_DIVERGENTE"
    TRIBUTO_INCONSISTENTE = "TRIBUTO_INCONSISTENTE"
    REGRA_LEIAUTE = "REGRA_LEIAUTE"
    LEIAUTE_INDISPONIVEL_NA_DATA = "LEIAUTE_INDISPONIVEL_NA_DATA"
    MODELO_SEM_MOTOR = "MODELO_SEM_MOTOR"
    CAPACIDADE_INDISPONIVEL = "CAPACIDADE_INDISPONIVEL"
    EVENTO_INEXISTENTE_NO_MODELO = "EVENTO_INEXISTENTE_NO_MODELO"
    #: Evento que existiu no leiaute e uma nota técnica revogou; `detail` cita a nota e a data.
    EVENTO_REVOGADO = "EVENTO_REVOGADO"
    EVENTO_FORA_DO_PRAZO = "EVENTO_FORA_DO_PRAZO"
    EVENTO_NAO_PERMITIDO_NO_ESTADO = "EVENTO_NAO_PERMITIDO_NO_ESTADO"
    DOCUMENTO_SEM_XML_AUTORIZADO = "DOCUMENTO_SEM_XML_AUTORIZADO"
    CERTIFICADO_CNPJ_BASE_DIVERGENTE = "CERTIFICADO_CNPJ_BASE_DIVERGENTE"
    #: O leiaute oficial vigente do documento ainda só aceita CNPJ (e chave) numérico.
    CNPJ_ALFANUMERICO_NAO_ACEITO = "CNPJ_ALFANUMERICO_NAO_ACEITO"
    AMBIENTE_PRODUCAO_NAO_HABILITADO = "AMBIENTE_PRODUCAO_NAO_HABILITADO"
    AUTORIZADOR_TIMEOUT = "AUTORIZADOR_TIMEOUT"
    EVENTO_NAO_ENCONTRADO = "EVENTO_NAO_ENCONTRADO"
    NUMERO_EM_USO = "NUMERO_EM_USO"
    ENTREGA_NAO_ENCONTRADA = "ENTREGA_NAO_ENCONTRADA"
    #: Distribuição DF-e do MDF-e: o autorizador mandou esperar (NT MDF-e 2015.002 §3.5 e §3.11) e o prazo gravado
    #: ainda não passou. `proxima_consulta_em` no corpo diz quando.
    DISTRIBUICAO_EM_ESPERA = "DISTRIBUICAO_EM_ESPERA"
    #: O NSU inicial só é informado uma vez, antes de a distribuição andar.
    DISTRIBUICAO_JA_CONFIGURADA = "DISTRIBUICAO_JA_CONFIGURADA"
    #: Distribuição DF-e da NF-e: o lote devolvido deixaria mais NSUs faltando do que um lote do leiaute comporta
    #: (50, NT 2014.002 §3.5). Determinístico: o mesmo pedido devolve o mesmo lote, então não é retentável.
    LOTE_DFE_INCONSISTENTE = "LOTE_DFE_INCONSISTENTE"
    #: Documento recebido só como resumo (`resNFe`): XML completo e PDF só depois da manifestação e da
    #: distribuição seguinte (NT 2014.002 §2).
    RECEBIDO_SEM_XML_COMPLETO = "RECEBIDO_SEM_XML_COMPLETO"
    #: O tenant não tem o documento na distribuição DF-e: evento de quem recebeu (tomador, destinatário) não
    #: nasce de documento que o tenant nunca recebeu.
    DOCUMENTO_RECEBIDO_NAO_ENCONTRADO = "DOCUMENTO_RECEBIDO_NAO_ENCONTRADO"
    #: O Ambiente Nacional recusou a manifestação do destinatário; `cstat` e `motivo` dele vão no corpo.
    MANIFESTACAO_RECUSADA = "MANIFESTACAO_RECUSADA"
    #: O autorizador respondeu e recusou o pedido no envelope (SOAP Fault, `ErroSefazDefinitivo`): não é queda de
    #: rede, repetir devolve a mesma recusa. Hoje só em `/v2/recebidos`.
    AUTORIZADOR_RECUSOU = "AUTORIZADOR_RECUSOU"
    AUTORIZACAO_DE_OUTRO_XML = "AUTORIZACAO_DE_OUTRO_XML"
    #: NFS-e de rota municipal (ABRASF 2.04) sem emissor utilizável. Mesmos valores de
    #: `app.nfse.abrasf204.roteamento.CodigoRotaMunicipal`; a `pendencia` vai no corpo.
    NFSE_ROTA_INDEFINIDA = "NFSE_ROTA_INDEFINIDA"
    NFSE_MUNICIPIO_SEM_REGISTRO = "NFSE_MUNICIPIO_SEM_REGISTRO"
    NFSE_PROVEDOR_MUNICIPAL_SEM_DRIVER = "NFSE_PROVEDOR_MUNICIPAL_SEM_DRIVER"
    NFSE_REGISTRO_MUNICIPAL_INCOMPLETO = "NFSE_REGISTRO_MUNICIPAL_INCOMPLETO"
    NFSE_REGISTRO_MUNICIPAL_INCOMPATIVEL = "NFSE_REGISTRO_MUNICIPAL_INCOMPATIVEL"
    NFSE_MUNICIPIO_NAO_HOMOLOGADO = "NFSE_MUNICIPIO_NAO_HOMOLOGADO"
    NFSE_CREDENCIAL_MUNICIPAL_AUSENTE = "NFSE_CREDENCIAL_MUNICIPAL_AUSENTE"
    NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO = "NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO"
    #: NFS-e nacional com `c_ind_op` fora do catálogo do indicador de operação (Anexo VII) ou fora de
    #: vigência na data da DPS. `situacao` (`inexistente` | `fora_de_vigencia`) vai no corpo.
    NFSE_CINDOP_INVALIDO = "NFSE_CINDOP_INVALIDO"
    #: Venda/pedido → documento (V7 §10.2): a referência não tem venda registrada neste tenant.
    VENDA_NAO_ENCONTRADA = "VENDA_NAO_ENCONTRADA"
    #: CSRT (NT 2018.005 §2.2): a UF já tem 5 CSRT gravados; o sexto exige revogar um antes.
    CSRT_LIMITE_DA_UF = "CSRT_LIMITE_DA_UF"
    #: Logotipo do emitente (`PUT /v1/me/logos/{documento}`): o motivo da recusa. A logo anterior continua valendo.
    LOGO_FORMATO_NAO_ACEITO = "LOGO_FORMATO_NAO_ACEITO"
    LOGO_GRANDE_DEMAIS = "LOGO_GRANDE_DEMAIS"
    LOGO_PIXELS_DEMAIS = "LOGO_PIXELS_DEMAIS"
    LOGO_ILEGIVEL = "LOGO_ILEGIVEL"
    #: Integra Contador (ADR 0042): o tenant não configurou a credencial do contrato com o Serpro.
    INTEGRA_CONTADOR_CREDENCIAL_AUSENTE = "INTEGRA_CONTADOR_CREDENCIAL_AUSENTE"
    #: Autenticação ou token recusado pelo Serpro (consumer key/secret, ou 401 depois da renovação).
    INTEGRA_CONTADOR_CREDENCIAL_INVALIDA = "INTEGRA_CONTADOR_CREDENCIAL_INVALIDA"
    #: A credencial selada não abre (chave-mestra trocada, banco restaurado de outro ambiente ou blob adulterado).
    INTEGRA_CONTADOR_CREDENCIAL_ILEGIVEL = "INTEGRA_CONTADOR_CREDENCIAL_ILEGIVEL"
    #: 400/404 do gateway: o pedido não passou da entrada; nada mudou na Receita.
    INTEGRA_CONTADOR_ENTRADA_INVALIDA = "INTEGRA_CONTADOR_ENTRADA_INVALIDA"
    #: 403 `AcessoNegado-ICGERENCIADOR-*` (credencial, jwt, contratante diferente do certificado).
    INTEGRA_CONTADOR_ACESSO_NEGADO = "INTEGRA_CONTADOR_ACESSO_NEGADO"
    #: 403 por falta de procuração no e-CAC ou de termo de autorização do procurador.
    INTEGRA_CONTADOR_PROCURACAO_AUSENTE = "INTEGRA_CONTADOR_PROCURACAO_AUSENTE"
    #: Recusa de negócio do serviço (`EntradaIncorreta-*`), com `codigo` e `texto` oficiais preservados.
    INTEGRA_CONTADOR_RECUSA_SERPRO = "INTEGRA_CONTADOR_RECUSA_SERPRO"
    #: Falha transitória sem efeito na Receita (leitura esgotou as tentativas, ou a escrita nem saiu).
    INTEGRA_CONTADOR_INACESSIVEL = "INTEGRA_CONTADOR_INACESSIVEL"
    #: `/Declarar` ou `/Emitir` falhou depois do envio: pode ter sido concluído. Reconciliar antes de repetir.
    INTEGRA_CONTADOR_RESULTADO_INDETERMINADO = "INTEGRA_CONTADOR_RESULTADO_INDETERMINADO"
    #: Transmissão de declaração em produção desligada (padrão): só o operador liga.
    INTEGRA_CONTADOR_TRANSMISSAO_DESLIGADA = "INTEGRA_CONTADOR_TRANSMISSAO_DESLIGADA"
    #: Declaração sem a confirmação explícita do ato perante a Receita.
    INTEGRA_CONTADOR_CONFIRMACAO_AUSENTE = "INTEGRA_CONTADOR_CONFIRMACAO_AUSENTE"
    #: Leitura de mensagem da Caixa Postal sem a confirmação da ciência da intimação (efeito legal).
    INTEGRA_CONTADOR_CIENCIA_NAO_CONFIRMADA = "INTEGRA_CONTADOR_CIENCIA_NAO_CONFIRMADA"
    #: Serviço com página de especificação que o Catálogo oficial baixado não lista: só no simulador.
    INTEGRA_CONTADOR_SERVICO_SEM_CATALOGO = "INTEGRA_CONTADOR_SERVICO_SEM_CATALOGO"
    #: Há operação do mesmo contribuinte e período ainda sem desfecho: reconciliar antes de outra.
    INTEGRA_CONTADOR_OPERACAO_EM_ABERTO = "INTEGRA_CONTADOR_OPERACAO_EM_ABERTO"
    #: A operação pedida não existe para este tenant.
    INTEGRA_CONTADOR_OPERACAO_NAO_ENCONTRADA = "INTEGRA_CONTADOR_OPERACAO_NAO_ENCONTRADA"
    #: Tipo de declaração (original/retificadora) diferente do que a Receita já tem para o período.
    INTEGRA_CONTADOR_TIPO_DECLARACAO_DIVERGENTE = "INTEGRA_CONTADOR_TIPO_DECLARACAO_DIVERGENTE"
    #: O CNPJ do certificado A1 ativo não é o do contratante cadastrado.
    INTEGRA_CONTADOR_CONTRATANTE_DIVERGENTE = "INTEGRA_CONTADOR_CONTRATANTE_DIVERGENTE"
    #: Conferência pela prévia do Simples pedida para caso que o motor não cobre com fonte.
    INTEGRA_CONTADOR_CONFERENCIA_NAO_SUPORTADA = "INTEGRA_CONTADOR_CONFERENCIA_NAO_SUPORTADA"
    #: Produção sem teto e orçamento definidos pelo dono (D37): nenhuma chamada cobrada sai.
    INTEGRA_CONTADOR_LIMITE_NAO_CONFIGURADO = "INTEGRA_CONTADOR_LIMITE_NAO_CONFIGURADO"
    #: O pedido estouraria o teto de requisições ou o orçamento da janela; nada foi enviado.
    INTEGRA_CONTADOR_LIMITE_EXCEDIDO = "INTEGRA_CONTADOR_LIMITE_EXCEDIDO"
    #: Pedido em nome de procurador sem termo de autorização válido (Autentica Procurador).
    INTEGRA_CONTADOR_PROCURADOR_SEM_TERMO = "INTEGRA_CONTADOR_PROCURADOR_SEM_TERMO"
    #: Termo de autorização que não é XML base64 com raiz `termoDeAutorizacao`; nada foi enviado.
    INTEGRA_CONTADOR_TERMO_INVALIDO = "INTEGRA_CONTADOR_TERMO_INVALIDO"
    #: Exportação em lote (ADR 0025): pedido inexistente, de outro tenant ou de outro solicitante (mesma resposta).
    EXPORTACAO_NAO_ENCONTRADA = "EXPORTACAO_NAO_ENCONTRADA"
    #: O tenant já tem o máximo de exportações em andamento.
    EXPORTACAO_LIMITE = "EXPORTACAO_LIMITE"
    #: O ZIP ainda não está pronto (ou o pedido falhou ou foi cancelado).
    EXPORTACAO_NAO_CONCLUIDA = "EXPORTACAO_NAO_CONCLUIDA"
    #: O ZIP passou do prazo e foi apagado; o XML fiscal continua guardado.
    EXPORTACAO_EXPIRADA = "EXPORTACAO_EXPIRADA"
    #: O pedido do acesso delegado sai dos documentos, direções ou período que o tenant concedeu.
    EXPORTACAO_FORA_DA_DELEGACAO = "EXPORTACAO_FORA_DA_DELEGACAO"
    #: Importação em lote de NFS-e com prévia (`/v2/{nfse-nacional,nfse-municipal}/importacoes`).
    IMPORTACAO_NAO_ENCONTRADA = "IMPORTACAO_NAO_ENCONTRADA"
    IMPORTACAO_ARQUIVO_INVALIDO = "IMPORTACAO_ARQUIVO_INVALIDO"
    IMPORTACAO_LIMITE = "IMPORTACAO_LIMITE"
    IMPORTACAO_FILA_CHEIA = "IMPORTACAO_FILA_CHEIA"
    IMPORTACAO_ENVIO_LENTO = "IMPORTACAO_ENVIO_LENTO"
    IMPORTACAO_ENVIO_ILEGIVEL = "IMPORTACAO_ENVIO_ILEGIVEL"
    IMPORTACAO_EXPIRADA = "IMPORTACAO_EXPIRADA"
    IMPORTACAO_JA_CONFIRMADA = "IMPORTACAO_JA_CONFIRMADA"
    IMPORTACAO_HASH_DIVERGENTE = "IMPORTACAO_HASH_DIVERGENTE"
    IMPORTACAO_SEM_LINHA_VALIDA = "IMPORTACAO_SEM_LINHA_VALIDA"
    IMPORTACAO_LINHA_NAO_EMITIDA = "IMPORTACAO_LINHA_NAO_EMITIDA"
    #: A empresa já tem o máximo de chaves adicionais em vigor (ou de principais anteriores em sobreposição).
    CHAVES_LIMITE = "CHAVES_LIMITE"
    REVOGACAO_SIMULTANEA = "REVOGACAO_SIMULTANEA"
    PRODUCAO_SERIA_PERDIDA = "PRODUCAO_SERIA_PERDIDA"
    SUSPENSO_PELA_PLATAFORMA = "SUSPENSO_PELA_PLATAFORMA"
    CREDENCIAL_JA_EM_USO = "CREDENCIAL_JA_EM_USO"
    CONSUMIDOR_NAO_ADOTAVEL = "CONSUMIDOR_NAO_ADOTAVEL"


@dataclass(frozen=True, slots=True)
class Definicao:
    """Tudo que o cliente precisa saber sem abrir o código."""

    status: int
    titulo: str
    mensagem: str
    proxima_acao: str
    retryable: bool = False
    origem: OrigemErro = OrigemErro.VALIDACAO


#: A ação de toda consulta de documento sem resposta: ela não prova nada sobre a nota (revisão fault4, R2).
CONSULTA_SO_LE = "a consulta só lê e pode ser repetida; não emita de novo até ela responder"
#: A ação das leituras que não falam de documento nosso (status do serviço, distribuição DF-e, MDF-e não encerrados):
#: só repetir. "Não emita de novo" não cabe nelas (revisão fault5).
LEITURA_SO_LE = "repita a consulta: ela só lê, e nada foi gravado"


CATALOGO: dict[CodigoErro, Definicao] = {
    CodigoErro.ESCOPO_INSUFICIENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=403,
        titulo="Escopo da chave insuficiente",
        mensagem="a chave de API não tem o escopo exigido por este método",
        proxima_acao=(
            "use uma chave com `emissao` para escrever, ou `leitura` para consultar; "
            "se a sua não tem, só a administração da plataforma emite uma com mais escopos ou mais prazo"
        ),
    ),
    CodigoErro.CERTIFICADO_AUSENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Certificado digital ausente",
        mensagem="o tenant não tem certificado A1 ativo",
        proxima_acao="envie o A1 em POST /v1/me/certificados e ative com POST /v1/me/certificados/{id}/ativar",
    ),
    CodigoErro.CSC_AUSENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="CSC da NFC-e ausente",
        mensagem="o QR Code v2 da NFC-e exige o CSC da UF e do ambiente, e o cofre não tem nenhum",
        proxima_acao=(
            "grave o CSC em PUT /v2/nfce/credenciais/csc, ou emita com versao_qrcode 3, que não usa CSC"
        ),
    ),
    CodigoErro.RNTRC_AUSENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="RNTRC do transportador ausente",
        mensagem="o documento exige o RNTRC do emitente, que não está no pedido nem no cofre",
        proxima_acao=(
            "grave o RNTRC do CNPJ emitente em PUT /v2/transportador/credenciais (tipo rntrc), ou envie-o no pedido"
        ),
    ),
    CodigoErro.TAF_AUSENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="TAF ou registro estadual ausente",
        mensagem=(
            "o CT-e OS exige o TAF (prestação interestadual) ou o registro estadual (prestação interna) do emitente, "
            "que não está no pedido nem no cofre"
        ),
        proxima_acao=(
            "grave o número do CNPJ emitente em PUT /v2/transportador/credenciais (tipo taf ou registro_estadual), "
            "ou envie-o no pedido"
        ),
    ),
    CodigoErro.CERTIFICADO_AMBIGUO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Mais de um certificado ativo",
        mensagem="o tenant tem mais de um certificado A1 ativo e o sistema não escolhe um deles às cegas",
        proxima_acao="ative apenas um certificado em POST /v1/me/certificados/{id}/ativar",
    ),
    CodigoErro.CERTIFICADO_VENCIDO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Certificado digital vencido",
        mensagem="o certificado ativo está fora do período de validade",
        proxima_acao="envie um A1 válido e ative; a assinatura não passa com certificado vencido",
    ),
    CodigoErro.CERTIFICADO_CADEIA_INVALIDA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Certificado fora da cadeia ICP-Brasil",
        mensagem="o certificado não foi emitido por AC credenciada na ICP-Brasil ou um elo da cadeia não serve",
        proxima_acao="envie o e-CNPJ A1 emitido por AC credenciada, com a chave privada correspondente",
    ),
    CodigoErro.CERTIFICADO_REVOGADO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Certificado revogado",
        mensagem="o certificado ou uma AC da cadeia consta na lista de certificados revogados do emissor",
        proxima_acao="envie um A1 novo e ative; certificado revogado não assina",
    ),
    CodigoErro.MUNICIPIO_NAO_ADERENTE: Definicao(
        origem=OrigemErro.MUNICIPIO,
        status=422,
        titulo="Município não aderente ao padrão nacional",
        mensagem="o município do emitente não está no padrão nacional da NFS-e",
        proxima_acao=(
            "confirme `municipio_ibge` na configuração fiscal; município fora do padrão nacional só "
            "emite pela rota municipal ABRASF 2.04, com o município registrado em `municipios_nfse`: no contrato v2, "
            "POST /v2/nfse-municipal/documentos (GET /v2/capacidades?municipio= diz se há driver)"
        ),
    ),
    CodigoErro.MUNICIPIO_SEM_DRIVER: Definicao(
        origem=OrigemErro.MUNICIPIO,
        status=422,
        titulo="Município sem emissão automática",
        mensagem=(
            "o município emite a NFS-e por sistema próprio e o motor não tem driver utilizável para ele; nada foi "
            "enviado"
        ),
        proxima_acao=(
            "não repita o pedido: emita no portal da prefeitura até o município ter driver, o que exige o manual, o "
            "XSD e a URL oficiais dele (leia `pendencia`)"
        ),
    ),
    CodigoErro.CREDENCIAL_MUNICIPAL_AUSENTE: Definicao(
        origem=OrigemErro.MUNICIPIO,
        status=422,
        titulo="Credencial municipal ausente",
        mensagem="o município exige credencial de webservice e o tenant não tem uma ativa e completa",
        proxima_acao="cadastre a credencial do tenant no município em POST /v1/credenciais-municipais",
    ),
    CodigoErro.CORPO_GRANDE_DEMAIS: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=413,
        titulo="Corpo da requisição grande demais",
        mensagem="o corpo passa do limite de 1 MiB; rotas que recebem arquivo têm limite próprio",
        proxima_acao="reduza o corpo ou divida o pedido; nada foi processado",
    ),
    CodigoErro.NFCE_NAO_SUPORTADA: Definicao(
        origem=OrigemErro.INTERNO,
        status=422,
        titulo="NFC-e não suportada",
        mensagem="NFC-e (modelo 65) não é gerada por este serviço",
        proxima_acao=(
            "use NFS-e para serviço; NFC-e exige CSC/`idToken` da UF e QR Code, que não estão no "
            "repositório. Não há rota de emissão para modelo 65"
        ),
    ),
    CodigoErro.NFE_REFORMA_SEM_FONTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="NF-e com IBS/CBS bloqueada",
        mensagem="emissão com o grupo IBS/CBS está bloqueada: falta o PL oficial de vigência",
        proxima_acao=(
            "emita sem `incluir_ibscbs`; o grupo exige `CST`/`cClassTrib` de fonte oficial com hash, "
            "que não está em sources/manifest.yaml"
        ),
    ),
    CodigoErro.DOCUMENTO_DE_SIMULACAO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Documento de simulação",
        mensagem="o documento foi emitido em simulação e nenhum autorizador o conhece; nada foi enviado",
        proxima_acao="use as rotas do /v2 que emitiram o documento, com a referência dele",
    ),
    CodigoErro.TRANSMISSAO_NAO_DISPONIVEL: Definicao(
        origem=OrigemErro.INTERNO,
        status=501,
        titulo="Transmissão não disponível",
        mensagem="este documento gera e assina XML; a transmissão não está disponível",
        proxima_acao=(
            "use a rota de geração e transmita pelo seu próprio meio; transmissão exige credenciamento "
            "do emitente na UF"
        ),
    ),
    CodigoErro.SIMULACAO_FISCAL_DESABILITADA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=403,
        titulo="Simulação fiscal desabilitada",
        mensagem="retornos fiscais sintéticos estão desabilitados neste ambiente",
        proxima_acao="habilite SIMULACAO_FISCAL_HABILITADA somente em ambiente não produtivo controlado",
    ),
    CodigoErro.REPRESENTACAO_BLOQUEADA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Representação por procuração bloqueada",
        mensagem="emissão por procurador ou com certificado de terceiro está bloqueada",
        proxima_acao=(
            "emita com o certificado do próprio emitente; o modelo não guarda o CNPJ do emitente "
            "separado do certificado (ADR 0005)"
        ),
    ),
    CodigoErro.DOCUMENTO_NAO_ENCONTRADO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=404,
        titulo="Documento não encontrado",
        mensagem="a chave informada não corresponde a documento deste tenant",
        proxima_acao="confira a chave; documentos de outra empresa não são acessíveis por esta credencial",
    ),
    CodigoErro.CANCELAMENTO_NFCE_CONFLITO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Conflito de cancelamento NFC-e",
        mensagem="já existe uma intenção de cancelamento para esta chave com outra justificativa",
        proxima_acao="consulte a intenção existente e repita somente com a mesma justificativa",
    ),
    CodigoErro.AUTORIZADOR_INACESSIVEL: Definicao(
        origem=OrigemErro.SEFAZ,
        status=504,
        titulo="Autorizador inacessível",
        mensagem="não foi possível obter resposta do autorizador",
        proxima_acao=(
            "`pode_ter_sido_processada` fala da operação fiscal da nota e só é false com prova de que nada foi enviado "
            "(recusa do motor antes de qualquer envio): então repita a MESMA requisição, com a mesma Idempotency-Key. Numa "
            f"consulta sem resposta ele é true: {CONSULTA_SO_LE}. No `/v2`, "
            "documento que ficou em `erro_envio` não é reenviado pela repetição (ela só devolve "
            "o gravado): emita com outra `referencia` e `substitui_referencia`. Nos demais casos, consulte a situação "
            "antes de reenviar"
        ),
        retryable=True,
    ),
    CodigoErro.EVENTO_SEQUENCIA_EM_USO: Definicao(
        origem=OrigemErro.SEFAZ,
        status=409,
        titulo="Sequência de evento já usada no autorizador",
        mensagem=(
            "o autorizador acusou duplicidade na sequência do evento, e este sistema não consegue provar "
            "que o evento registrado lá é o deste pedido"
        ),
        proxima_acao=(
            "o evento NÃO foi registrado por este pedido; consulte o documento no autorizador e, se o evento "
            "ainda for necessário, repita o pedido: ele sairá na sequência seguinte"
        ),
    ),
    CodigoErro.IDEMPOTENCIA_EM_ANDAMENTO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Requisição com a mesma chave em andamento",
        mensagem="outra requisição com a mesma chave de idempotência ainda está sendo processada",
        proxima_acao="aguarde e repita a mesma requisição; a chave de idempotência garante um só documento",
        retryable=True,
    ),
    CodigoErro.PEDIDO_INVALIDO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Pedido inválido",
        mensagem="o pedido tem dado inválido para montar o documento",
        proxima_acao="corrija o campo citado em `detail` e envie de novo",
    ),
    CodigoErro.CONTINGENCIA_NAO_SUPORTADA: Definicao(
        origem=OrigemErro.INTERNO,
        status=501,
        titulo="Contingência não suportada",
        mensagem="não há contingência (SVC/EPEC/offline) implementada",
        proxima_acao=(
            "aguarde a fonte oficial de contingência por documento; nenhum modo alternativo é ativado "
            "por parâmetro"
        ),
    ),
    CodigoErro.COTA_EXCEDIDA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=429,
        retryable=True,
        titulo="Cota de emissão excedida",
        mensagem="o tenant passou do limite de emissões na janela de tempo",
        proxima_acao=(
            "aguarde o tempo de `Retry-After` e repita; se a operação é legítima nesse volume, "
            "fale com o suporte para revisar a cota do plano"
        ),
    ),
    CodigoErro.TRILHA_INDISPONIVEL: Definicao(
        origem=OrigemErro.INTERNO,
        status=503,
        retryable=True,
        titulo="Trilha de auditoria indisponível",
        mensagem="não foi possível registrar o uso do certificado; nada foi assinado nem enviado com ele",
        proxima_acao="repita em alguns segundos; se persistir, é incidente de infraestrutura (banco de dados)",
    ),
    CodigoErro.GERADOR_DE_PDF_OCUPADO: Definicao(
        origem=OrigemErro.INTERNO,
        status=503,
        retryable=True,
        titulo="Gerador de PDF ocupado",
        mensagem="há PDFs demais sendo gerados agora; o documento não foi alterado",
        proxima_acao="repita depois do tempo de `Retry-After`",
    ),
    CodigoErro.LOGO_OCUPADO: Definicao(
        origem=OrigemErro.INTERNO,
        status=503,
        retryable=True,
        titulo="Logotipos demais sendo processados",
        mensagem="há logotipos demais sendo processados agora; nada foi alterado",
        proxima_acao="repita depois do tempo de `Retry-After`",
    ),
    CodigoErro.CALCULO_OCUPADO: Definicao(
        origem=OrigemErro.INTERNO,
        status=503,
        retryable=True,
        titulo="Cálculos grandes demais em andamento",
        mensagem="há cálculos de muitos itens em andamento agora; nada foi calculado nem gravado",
        proxima_acao="repita o mesmo pedido depois do tempo de `Retry-After`, um cálculo grande por vez; com todas as vagas ocupadas, até ele pode ser recusado",
    ),
    CodigoErro.LIMITADOR_INDISPONIVEL: Definicao(
        origem=OrigemErro.INTERNO,
        status=503,
        retryable=True,
        titulo="Limitador de emissão indisponível",
        mensagem="não foi possível contar a cota de emissão; a política é falhar fechada",
        proxima_acao="repita em alguns segundos; se persistir, é incidente de infraestrutura, não cota",
    ),
    CodigoErro.SIMPLES_NAO_SUPORTADO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Combinação do Simples não suportada",
        mensagem="falta a regra com fonte oficial, ou um dado, para calcular esta combinação do Simples",
        proxima_acao=(
            "leia `motivo` e `fonte_faltante`; não há cálculo alternativo nem valor zero no lugar. "
            "Se a prévia recusou, veja se POST /v1/tributario/simples/apuracao cobre o caso"
        ),
    ),
    CodigoErro.EMITENTE_CPF_NAO_SUPORTADO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Operação não prevista para emitente pessoa física",
        mensagem="a NT do emitente CPF não prevê esta operação para pessoa física",
        proxima_acao="leia `fonte`; nada foi numerado nem transmitido. Use a operação que a NT prevê para o CPF",
    ),
    CodigoErro.EMITENTE_CPF_NAO_CADASTRADO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Emitente pessoa física sem cadastro para a série",
        mensagem="o CPF, a UF e a IE do emitente não estão cadastrados no tenant para a série pedida",
        proxima_acao="cadastre em PUT /v1/me/produtores-rurais/{serie} (série 920 a 969) e repita o pedido",
    ),
    CodigoErro.SERIE_DO_PRODUTOR_EM_USO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Série do produtor rural já numerada",
        mensagem="a série já teve número reservado ou documento; o emitente dela não muda nem é apagado",
        proxima_acao=(
            "cadastre o novo CPF, UF ou IE em outra série de 920 a 969; o vínculo desta série fica como está "
            "(NT 2018.001 v1.10, 3.2: numeração sequencial por CPF)"
        ),
    ),
    CodigoErro.CERTIFICADO_CPF_DIVERGENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Certificado não é o e-CPF do emitente",
        mensagem="o certificado ativo não tem o CPF do emitente (NT 2018.001 v1.10, F03A, rejeição 227)",
        proxima_acao="ative o e-CPF do produtor em POST /v1/me/certificados",
    ),
    CodigoErro.SIMPLES_SEM_TABELA_VIGENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Competência sem tabela do Simples",
        mensagem="não há tabela do Simples carregada para a competência informada",
        proxima_acao=(
            "informe competência dentro da vigência devolvida em `detail`; a primeira tabela carregada vale de "
            "2018-01 em diante"
        ),
    ),
    CodigoErro.SIMPLES_DIVERGENCIA_DE_FONTES: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Lei e resolução do CGSN divergem nesta célula do Simples",
        mensagem=(
            "a lei complementar e a resolução do CGSN trazem números diferentes para esta célula; o motor não "
            "escolhe um deles"
        ),
        proxima_acao=(
            "leia `fonte_faltante`: o cálculo volta quando a resolução e a lei ficarem iguais. Nada foi calculado "
            "nem enviado"
        ),
    ),
    CodigoErro.TRIBUTO_NAO_SUPORTADO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Regime não coberto pelo cálculo por item",
        mensagem="o cálculo por regime não cobre o regime pedido",
        proxima_acao=(
            "leia `motivo`, `detail` e `fonte_faltante`: no Simples Nacional use POST "
            "/v1/tributario/simples/previa; o MEI recolhe valor fixo e não tem cálculo por item"
        ),
    ),
    CodigoErro.ALIQUOTA_REFERENCIA_AUSENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Ano sem alíquota de referência",
        mensagem="não há alíquota de referência de CBS/IBS para o ano informado",
        proxima_acao=(
            "em POST /v1/tax/simular, informe `aliquota_cbs` e `aliquota_ibs` explicitamente; na apuração, "
            "grave as alíquotas do ano com o ato que as sustenta em PUT /v1/me/aliquotas-ibscbs/{ano} e "
            "consolide de novo. Só há número publicado para 2026 e 2027, e o motor não usa "
            "alíquota padrão no lugar"
        ),
    ),
    CodigoErro.ALIQUOTA_ISS_AUSENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Alíquota de ISS não configurada",
        mensagem=(
            "o município do tenant não tem alíquota de ISS configurada no ambiente da apuração: o ISS da fatura "
            "é indeterminado, e o IBS/CBS, que tem o ISS na base, não foi calculado"
        ),
        proxima_acao=(
            "informe `aliquota_iss` (fração de 0 a 1; zero configurado é aceito e calcula ISS zero) em PUT "
            "/v1/me/config-fiscal, no mesmo ambiente da apuração, e consolide de novo em POST /v1/apuracoes. "
            "Não há valor zero no lugar da alíquota ausente"
        ),
    ),
    CodigoErro.CALCULO_TRIBUTARIO_INVALIDO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Cálculo de IBS/CBS recusado",
        mensagem=(
            "o motor de IBS/CBS recusou a entrada da fatura (valor de serviço não positivo, base negativa, alíquota "
            "fora de 0..1 ou só uma das duas alíquotas)"
        ),
        proxima_acao=(
            "confira a fatura citada em `pendencias` (o `detalhe` diz qual entrada foi recusada); "
            "corrija o dado de origem e consolide a competência de novo. Não há valor zero no lugar"
        ),
    ),
    CodigoErro.ISS_NAO_APURADO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="ISS da nota não apurado pela SEFIN",
        mensagem=(
            "a NFS-e foi emitida com os tributos do pedido, e o ISS dela é o que a SEFIN apurou; a nota autorizada "
            "guardada não traz `vISSQN` e é tributável, então o ISS da fatura é indeterminado"
        ),
        proxima_acao=(
            "reconsulte a nota em POST /v2/nfse-nacional/documentos/{referencia}/reconsultar para guardar a NFS-e "
            "que a SEFIN gerou e consolide de novo em POST /v1/apuracoes. A alíquota da configuração fiscal não "
            "entra no lugar"
        ),
    ),
    CodigoErro.APURACAO_PENDENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Apuração pendente",
        mensagem=(
            "a apuração tem fatura cujo tributo não pôde ser calculado e não está fechada; nenhuma "
            "guia sai dela"
        ),
        proxima_acao=(
            "leia `pendencias` (fatura, código e detalhe de cada uma), resolva a causa e consolide de "
            "novo em POST /v1/apuracoes. ALIQUOTA_REFERENCIA_AUSENTE: grave as alíquotas de CBS e IBS do "
            "ano, com o ato que as sustenta, em PUT /v1/me/aliquotas-ibscbs/{ano}; "
            "ALIQUOTA_ISS_AUSENTE: informe `aliquota_iss` em PUT /v1/me/config-fiscal, no ambiente da "
            "apuração; CALCULO_TRIBUTARIO_INVALIDO: corrija a entrada da fatura citada; ISS_NAO_APURADO: "
            "reconsulte a NFS-e citada"
        ),
    ),
    CodigoErro.ALIQUOTA_REFERENCIA_OFICIAL_VIGENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Ano com alíquota de referência oficial",
        mensagem=(
            "o ano tem alíquota de referência oficial de CBS/IBS, que sempre prevalece; alíquota "
            "informada não a substitui e nada foi gravado"
        ),
        proxima_acao=(
            "não grave alíquota para este ano: a apuração usa a referência oficial (GET "
            "/v1/tax/aliquotas/{ano}). Para comparar com outra alíquota, use POST /v1/tax/simular com "
            "`aliquota_cbs` e `aliquota_ibs`"
        ),
    ),
    CodigoErro.ALIQUOTA_INFORMADA_NAO_ENCONTRADA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=404,
        titulo="Alíquota informada não encontrada",
        mensagem="o tenant não tem alíquota de IBS/CBS informada para o ano",
        proxima_acao=(
            "grave com PUT /v1/me/aliquotas-ibscbs/{ano} informando `aliquota_cbs`, `aliquota_ibs` "
            "(frações de 0 a 1) e `fonte_ato`"
        ),
    ),
    CodigoErro.IDEMPOTENCIA_CONFLITO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Referência já usada com outro pedido",
        mensagem="a mesma referência já existe com corpo diferente; nada foi alterado",
        proxima_acao="gere uma referência nova para um pedido diferente; para a tentativa nova de pedido rejeitado, envie `substitui_referencia`",
    ),
    CodigoErro.IDEMPOTENCIA_CABECALHO_DIVERGENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Idempotency-Key diferente da referência",
        mensagem="o cabeçalho Idempotency-Key precisa ser igual à `referencia` do corpo",
        proxima_acao="envie o mesmo valor nos dois lugares",
    ),
    CodigoErro.TENTATIVA_ANTERIOR_NAO_FINAL: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="A venda já tem nota, ou tentativa sem desfecho",
        mensagem=(
            "`substitui_referencia` só vale para documento rejeitado ou com erro de envio, e só "
            "se nenhuma tentativa da mesma venda (a cadeia de substitui_referencia, no mesmo ambiente) está autorizada, "
            "sem desfecho ou com a chave autorizada para outro XML; duas substitutas simultâneas: uma sai, a outra recebe "
            "este 409. Documento fiscal novo (sem substitui_referencia), como a substituição, o ajuste ou o complemento "
            "fiscal, não é tentativa da venda e não é barrado. Vale em todo modelo que aceita o campo (o lote da NFS-e municipal não "
            "aceita)"
        ),
        proxima_acao=(
            "reconsulte a tentativa citada em `referencia` (pode não ser a anterior); se ela estiver autorizada, a venda "
            "já tem nota e não há o que substituir"
        ),
    ),
    CodigoErro.TOTAL_DIVERGENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Total diferente da soma dos itens",
        mensagem="um total do pedido não é a soma exata dos itens",
        proxima_acao="corrija o total citado em `detalhes` (diferença em centavos) e envie de novo",
    ),
    CodigoErro.TRIBUTO_INCONSISTENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Valor do tributo diferente de base vezes alíquota",
        mensagem="um valor de tributo não é base x alíquota arredondado pela ABNT NBR 5891 (empate para o par)",
        proxima_acao="confira o item e a tag citados em `detalhes`; o serviço não recalcula",
    ),
    CodigoErro.REGRA_LEIAUTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Regra do leiaute violada",
        mensagem="o pedido viola uma regra do leiaute que dá para conferir sem a autoridade",
        proxima_acao="corrija o campo citado em `detalhes`",
    ),
    CodigoErro.LEIAUTE_INDISPONIVEL_NA_DATA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Leiaute indisponível na data de transmissão",
        mensagem="este serviço não tem instalado o leiaute que o autorizador valida hoje no ambiente pedido",
        proxima_acao="transmita a partir de `vigente_desde`, em `detalhes`, com o mesmo pedido; GET /v2/capacidades?data= diz o leiaute de cada dia",
    ),
    CodigoErro.MODELO_SEM_MOTOR: Definicao(
        origem=OrigemErro.INTERNO,
        status=501,
        titulo="Modelo sem motor no contrato v2",
        mensagem="este modelo ainda não é emitido pelo contrato v2",
        proxima_acao="consulte GET /v2/capacidades; não insista nesta rota até o modelo aparecer com `motor_v2: true`",
    ),
    CodigoErro.CAPACIDADE_INDISPONIVEL: Definicao(
        origem=OrigemErro.INTERNO,
        status=409,
        titulo="Capacidade ainda não implementada",
        mensagem="o modelo tem esta capacidade na fonte oficial, mas o serviço ainda não a faz",
        proxima_acao="consulte GET /v2/capacidades; não insista",
    ),
    CodigoErro.EVENTO_INEXISTENTE_NO_MODELO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Evento inexistente no modelo",
        mensagem="a fonte oficial não define este evento para o modelo",
        proxima_acao="confira o tipo de evento em GET /v2/capacidades",
    ),
    CodigoErro.EVENTO_REVOGADO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Evento revogado",
        mensagem="uma nota técnica revogou este evento; nada foi enviado",
        proxima_acao="siga o que `detail` indica no lugar do evento; os vigentes estão em GET /v2/capacidades",
    ),
    CodigoErro.EVENTO_FORA_DO_PRAZO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Evento fora do prazo",
        mensagem="o prazo da fonte oficial para este evento venceu",
        proxima_acao="siga o procedimento da UF para documento fora do prazo; o serviço não transmite evento vencido",
    ),
    CodigoErro.EVENTO_NAO_PERMITIDO_NO_ESTADO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Evento não permitido no estado do documento",
        mensagem="o estado atual do documento não admite este evento",
        proxima_acao="consulte o documento; só documento autorizado com prova recebe cancelamento",
    ),
    CodigoErro.DOCUMENTO_SEM_XML_AUTORIZADO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Documento sem XML autorizado",
        mensagem="o documento não tem XML com prova da autoridade",
        proxima_acao="reconsulte o documento; XML e PDF só existem com prova",
    ),
    CodigoErro.CERTIFICADO_CNPJ_BASE_DIVERGENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="CNPJ-base do certificado diferente do emitente",
        mensagem="as 8 primeiras posições do CNPJ do certificado diferem das do emitente (MOC 7.0, Anexo I, regra 213)",
        proxima_acao="ative o certificado do CNPJ emitente em POST /v1/me/certificados",
    ),
    CodigoErro.CNPJ_ALFANUMERICO_NAO_ACEITO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Leiaute sem CNPJ alfanumérico",
        mensagem=(
            "o leiaute oficial vigente deste documento ainda só aceita CNPJ e chave de acesso numéricos "
            "(o XSD ainda exige 14 e 44 dígitos)"
        ),
        proxima_acao=(
            "use um estabelecimento com CNPJ numérico para esta operação, ou aguarde o leiaute novo; "
            "o CNPJ alfanumérico não está errado"
        ),
    ),
    CodigoErro.AMBIENTE_PRODUCAO_NAO_HABILITADO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=403,
        titulo="Produção não habilitada",
        mensagem="o tenant não tem produção habilitada para este modelo",
        proxima_acao=(
            "use `homologacao` (ou `simulacao` no /v2); produção depende de habilitação do dono por modelo "
            f"({', '.join(MODELOS_HABILITAVEIS)}) e do escopo `producao` na chave"
        ),
    ),
    CodigoErro.AUTORIZADOR_TIMEOUT: Definicao(
        origem=OrigemErro.SEFAZ,
        status=504,
        titulo="Autorizador sem resposta depois do envio",
        mensagem="o pedido saiu e o autorizador não respondeu: o documento pode ter sido processado",
        proxima_acao="não reenvie: chame POST .../reconsultar com a mesma referência e só depois decida",
        retryable=True,
    ),
    CodigoErro.EVENTO_NAO_ENCONTRADO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=404,
        titulo="Evento não encontrado",
        mensagem="não há pedido de evento com esta idempotência na referência deste tenant",
        proxima_acao="liste GET .../documentos/{referencia}/eventos e use a idempotência de um evento pedido",
    ),
    CodigoErro.NUMERO_EM_USO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Número já usado na série",
        mensagem="o número explícito já tem documento nesta série ou está numa faixa inutilizada",
        proxima_acao="consulte GET /v2/{modelo}/series/{serie}; para reaproveitar número rejeitado use "
        "`substitui_referencia`",
    ),
    CodigoErro.ENTREGA_NAO_ENCONTRADA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=404,
        titulo="Entrega de webhook não encontrada",
        mensagem="não há entrega de webhook com este identificador para este tenant",
        proxima_acao="liste GET /v1/me/webhook/entregas e use o id de uma entrega deste tenant",
    ),
    CodigoErro.VENDA_NAO_ENCONTRADA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=404,
        titulo="Venda não encontrada",
        mensagem="não há venda com esta referência para este tenant",
        proxima_acao="registre a venda em POST /v2/vendas antes de confirmar o pagamento",
    ),
    CodigoErro.EXPORTACAO_NAO_ENCONTRADA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=404,
        titulo="Exportação não encontrada",
        mensagem="não há exportação com este identificador para esta credencial",
        proxima_acao="liste GET /v1/exportacoes e use o id de um pedido feito por esta credencial",
    ),
    CodigoErro.EXPORTACAO_LIMITE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=429,
        titulo="Limite de exportações em andamento",
        mensagem="o tenant já tem o máximo de exportações pendentes ou em processamento; nada foi criado",
        proxima_acao="aguarde uma exportação terminar (GET /v1/exportacoes) ou cancele uma em DELETE /v1/exportacoes/{id}",
        retryable=True,
    ),
    CodigoErro.REVOGACAO_SIMULTANEA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Acesso revogado durante o pedido",
        mensagem="a plataforma revogou o acesso da empresa enquanto este pedido de chave esperava; nada foi criado nem trocado",
        proxima_acao="confira o motivo com a plataforma e, se a empresa ainda deve ter chave, repita o pedido",
    ),
    CodigoErro.CHAVES_LIMITE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Limite de chaves da empresa",
        mensagem="a empresa já tem o máximo de chaves em vigor; nada foi criado nem trocado",
        proxima_acao="revogue uma chave em DELETE /v1/consumidor/tenants/{tenant_id}/chaves/{chave_id} e repita o pedido",
    ),
    CodigoErro.PRODUCAO_SERIA_PERDIDA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="A empresa pararia de emitir em produção",
        mensagem="a chave atual emite em produção e a nova não emitiria; nada foi trocado",
        proxima_acao=(
            "confirme com quem é dono da empresa e repita com `confirmar_perda_de_producao: true`; quem devolve a produção é a "
            "plataforma"
        ),
    ),
    CodigoErro.SUSPENSO_PELA_PLATAFORMA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Suspenso pela plataforma",
        mensagem="a plataforma suspendeu este consumidor, e só ela o reativa; nada mudou",
        proxima_acao="fale com a administração da plataforma",
    ),
    CodigoErro.CONSUMIDOR_NAO_ADOTAVEL: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Consumidor que o serviço não pode adotar",
        mensagem="há na lista consumidor de outro serviço, ou o padrão do motor; nenhum foi adotado",
        proxima_acao="tire da lista os ids de `recusados`, ou tire cada um do outro serviço antes",
    ),
    CodigoErro.CREDENCIAL_JA_EM_USO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="A credencial deste pedido já foi usada ou encerrada",
        mensagem="este pedido já foi atendido e a credencial dele não se repõe mais; nada mudou",
        proxima_acao="use a credencial já entregue; se ela se perdeu, repita com outra `Idempotency-Key`",
    ),
    CodigoErro.EXPORTACAO_NAO_CONCLUIDA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Exportação sem arquivo pronto",
        mensagem="o ZIP desta exportação não está pronto: ela está pendente, em processamento, falhou ou foi cancelada",
        proxima_acao="acompanhe `estado` e `progresso` em GET /v1/exportacoes/{id}; se falhou, peça de novo",
    ),
    CodigoErro.EXPORTACAO_EXPIRADA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=410,
        titulo="Exportação expirada",
        mensagem="o ZIP passou do prazo de disponibilidade e foi apagado; o XML fiscal continua guardado",
        proxima_acao="peça a exportação de novo em POST /v1/exportacoes",
    ),
    CodigoErro.EXPORTACAO_FORA_DA_DELEGACAO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=403,
        titulo="Exportação fora do acesso delegado",
        mensagem="o pedido inclui documento, direção ou período que o tenant não concedeu a este acesso",
        proxima_acao="consulte a delegação do vínculo e peça só o que ela cobre; ampliar é ato do tenant",
    ),
    CodigoErro.IMPORTACAO_NAO_ENCONTRADA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=404,
        titulo="Importação não encontrada",
        mensagem="não há importação com este identificador para esta credencial neste modelo",
        proxima_acao="use o `id` devolvido pela prévia, com a credencial que a pediu",
    ),
    CodigoErro.IMPORTACAO_ARQUIVO_INVALIDO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Arquivo de importação inválido",
        mensagem="o arquivo não pôde ser lido com segurança; nenhuma prévia foi criada",
        proxima_acao="corrija o que `detail` aponta (cabeçalho, separador, codificação, aspas ou tamanho) e envie de novo",
    ),
    CodigoErro.IMPORTACAO_LIMITE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=429,
        titulo="Limite de importações abertas",
        mensagem="o tenant já tem o máximo de prévias e importações em andamento; nada foi criado",
        proxima_acao="aguarde uma importação terminar ou uma prévia vencer antes de enviar outro arquivo",
        retryable=True,
    ),
    CodigoErro.IMPORTACAO_FILA_CHEIA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=429,
        titulo="Envios de importação demais ao mesmo tempo",
        mensagem="há arquivos demais sendo recebidos e lidos agora; este não foi lido e nada foi criado",
        proxima_acao="aguarde o tempo de `Retry-After` e envie de novo; mande um arquivo por vez",
        retryable=True,
    ),
    CodigoErro.IMPORTACAO_ENVIO_LENTO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=408,
        titulo="Envio do arquivo não terminou no prazo",
        mensagem="o arquivo não chegou inteiro no prazo; ele não foi lido e nada foi criado",
        proxima_acao="envie de novo por uma conexão mais rápida, ou divida o arquivo em outros menores",
        retryable=True,
    ),
    CodigoErro.IMPORTACAO_ENVIO_ILEGIVEL: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=400,
        titulo="Formulário do envio ilegível",
        mensagem="o corpo não é um `multipart/form-data` legível; nada foi criado",
        proxima_acao=(
            "confira o `boundary` e o `charset` do `Content-Type` (UTF-8, ou nenhum) e o tamanho dos campos de texto; "
            "deixe a biblioteca HTTP montar o formulário"
        ),
    ),
    CodigoErro.IMPORTACAO_EXPIRADA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=410,
        titulo="Importação expirada",
        mensagem="a prévia venceu ou foi descartada, ou o conteúdo das linhas passou do prazo de guarda e foi apagado",
        proxima_acao="envie o arquivo de novo: a referência de cada linha impede nota repetida",
    ),
    CodigoErro.IMPORTACAO_JA_CONFIRMADA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Importação já confirmada",
        mensagem="esta importação já foi confirmada; a confirmação vale uma vez só e nada foi repetido",
        proxima_acao="acompanhe a emissão em GET /v2/{modelo}/importacoes/{id}",
    ),
    CodigoErro.IMPORTACAO_HASH_DIVERGENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Hash diferente do da prévia",
        mensagem="o hash informado não é o da prévia desta importação; nada foi emitido",
        proxima_acao="leia a prévia, confira o conteúdo e confirme com o `hash_previa` que ela devolveu",
    ),
    CodigoErro.IMPORTACAO_SEM_LINHA_VALIDA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Prévia sem linha válida",
        mensagem="nenhuma linha desta prévia pode ser emitida",
        proxima_acao="baixe as recusadas, corrija e envie um arquivo novo",
    ),
    CodigoErro.IMPORTACAO_LINHA_NAO_EMITIDA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Linha da importação não emitida",
        mensagem=(
            "a linha não chegou à autoridade fiscal: a credencial perdeu o acesso, o processamento falhou repetidas vezes, a "
            "importação foi cancelada ou o prazo de espera acabou"
        ),
        proxima_acao="veja o motivo na linha e reenvie-a com a mesma referência depois de resolver a causa",
    ),
    CodigoErro.LOGO_FORMATO_NAO_ACEITO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Formato de logotipo não aceito",
        mensagem="o logotipo precisa ser um arquivo PNG ou JPEG; nada foi alterado",
        proxima_acao="converta a imagem para PNG ou JPEG e envie de novo",
    ),
    CodigoErro.LOGO_GRANDE_DEMAIS: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Logotipo grande demais",
        mensagem="o arquivo do logotipo passa de 1 MiB (1.048.576 bytes); nada foi alterado",
        proxima_acao="reduza o arquivo e envie de novo",
    ),
    CodigoErro.LOGO_PIXELS_DEMAIS: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Logotipo com pixels demais",
        mensagem="a imagem passa de 4.000.000 de pixels; nada foi alterado",
        proxima_acao="reduza as medidas da imagem e envie de novo",
    ),
    CodigoErro.LOGO_ILEGIVEL: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Logotipo ilegível",
        mensagem="o arquivo do logotipo não pôde ser lido (base64 inválido, imagem incompleta ou JPEG com varreduras demais); nada foi alterado",
        proxima_acao="confira o base64 e o arquivo e envie de novo",
    ),
    CodigoErro.CSRT_LIMITE_DA_UF: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Limite de CSRT da UF",
        mensagem="a UF já tem 5 CSRT gravados (NT 2018.005 §2.2); nada foi alterado",
        proxima_acao=(
            "apague um CSRT revogado em DELETE /v1/me/responsavel-tecnico/csrt/{uf}/{id_csrt} "
            "ou regrave um idCSRT existente"
        ),
    ),
    CodigoErro.INTEGRA_CONTADOR_CREDENCIAL_AUSENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Credencial do Integra Contador ausente",
        mensagem="o tenant não tem a credencial do contrato do Integra Contador configurada; nada foi enviado",
        proxima_acao=(
            "o dono do tenant grava consumer key, consumer secret e CNPJ do contratante em "
            "PUT /v1/me/integra-contador/credencial (contrato na Loja Serpro: D33 a D35)"
        ),
    ),
    CodigoErro.INTEGRA_CONTADOR_CREDENCIAL_INVALIDA: Definicao(
        origem=OrigemErro.SEFAZ,
        status=502,
        titulo="Credencial do Integra Contador recusada",
        mensagem="o Serpro recusou a autenticação do contratante; nada foi enviado ao serviço",
        proxima_acao=(
            "confira consumer key e secret na Área do Cliente do Serpro e regrave a credencial; repetir com a "
            "mesma credencial dá a mesma recusa"
        ),
    ),
    CodigoErro.INTEGRA_CONTADOR_CREDENCIAL_ILEGIVEL: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Credencial do Integra Contador ilegível",
        mensagem=(
            "a credencial selada deste tenant não abre com a chave-mestra atual (chave trocada, banco restaurado "
            "de outro ambiente ou registro adulterado); nada foi enviado"
        ),
        proxima_acao=(
            "o dono do tenant grava de novo consumer key e secret em PUT /v1/me/integra-contador/credencial"
        ),
    ),
    CodigoErro.INTEGRA_CONTADOR_ENTRADA_INVALIDA: Definicao(
        origem=OrigemErro.SEFAZ,
        status=422,
        titulo="Pedido recusado na entrada do Integra Contador",
        mensagem="o gateway recusou o pedido (400 ou 404); nada mudou na Receita",
        proxima_acao="leia `mensagens` (código e texto oficiais), corrija o pedido e envie de novo",
    ),
    CodigoErro.INTEGRA_CONTADOR_ACESSO_NEGADO: Definicao(
        origem=OrigemErro.SEFAZ,
        status=502,
        titulo="Acesso negado pelo Integra Contador",
        mensagem="o gerenciador do Integra Contador negou o acesso (403); a requisição é cobrada",
        proxima_acao=(
            "confira se o CNPJ do contratante é o do e-CNPJ da contratação e se o contrato está ativo; não "
            "repita antes de corrigir"
        ),
    ),
    CodigoErro.INTEGRA_CONTADOR_PROCURACAO_AUSENTE: Definicao(
        origem=OrigemErro.SEFAZ,
        status=502,
        titulo="Procuração ausente no e-CAC",
        mensagem=(
            "o autor do pedido não tem procuração do contribuinte no e-CAC para o serviço, ou falta o termo de "
            "autorização do procurador (403, cobrado)"
        ),
        proxima_acao=(
            "o contribuinte outorga a procuração no e-CAC com o código do serviço (PGDAS-D: 00146) e só então se "
            "repete o pedido"
        ),
    ),
    CodigoErro.INTEGRA_CONTADOR_RECUSA_SERPRO: Definicao(
        origem=OrigemErro.SEFAZ,
        status=422,
        titulo="Recusa do serviço da Receita",
        mensagem="o serviço recusou o pedido com mensagem de negócio; nada foi gravado na Receita",
        proxima_acao="leia `mensagens` (código e texto oficiais), corrija a causa e envie de novo",
    ),
    CodigoErro.INTEGRA_CONTADOR_INACESSIVEL: Definicao(
        origem=OrigemErro.SEFAZ,
        status=503,
        titulo="Integra Contador inacessível",
        mensagem="o Integra Contador não respondeu ou respondeu erro transitório; nada mudou na Receita",
        proxima_acao="tente de novo em instantes, com a mesma `Idempotency-Key` quando houver",
        retryable=True,
    ),
    CodigoErro.INTEGRA_CONTADOR_RESULTADO_INDETERMINADO: Definicao(
        origem=OrigemErro.SEFAZ,
        status=504,
        titulo="Resultado indeterminado no Integra Contador",
        mensagem=(
            "a declaração ou a guia foi enviada e a resposta se perdeu (504, 5xx, 429 ou queda): a Receita pode "
            "ter concluído"
        ),
        proxima_acao=(
            "não envie de novo: chame POST /v1/integra-contador/operacoes/{id}/reconciliar, que consulta a "
            "Receita e decide"
        ),
    ),
    CodigoErro.INTEGRA_CONTADOR_TRANSMISSAO_DESLIGADA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=403,
        titulo="Transmissão ao Integra Contador desligada",
        mensagem="a transmissão de declaração e a emissão de guia ou documento em produção estão desligadas nesta instalação (padrão)",
        proxima_acao=(
            "o operador liga INTEGRA_CONTADOR_TRANSMISSAO_HABILITADA só com a autorização escrita do dono para o "
            "CNPJ (D38); use ambiente=simulacao para testar o fluxo"
        ),
    ),
    CodigoErro.INTEGRA_CONTADOR_CONFIRMACAO_AUSENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Confirmação da declaração ausente",
        mensagem="declarar é ato oficial perante a Receita e exige confirmação explícita; nada foi enviado",
        proxima_acao="envie `confirmacao` com o CNPJ do contribuinte e o período de apuração do próprio pedido",
    ),
    CodigoErro.INTEGRA_CONTADOR_CIENCIA_NAO_CONFIRMADA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Ciência da intimação não confirmada",
        mensagem=(
            "abrir uma mensagem da Caixa Postal registra a ciência da intimação na Receita (art. 23, § 2º, III, do "
            "Decreto 70.235/1972) e abre prazo para o contribuinte; nada foi enviado"
        ),
        proxima_acao=(
            "se o efeito é desejado, envie `confirmar_ciencia: true` no pedido de MSGDETALHAMENTO62; para só ver a "
            "lista, use MSGCONTRIBUINTE61, que não registra ciência"
        ),
    ),
    CodigoErro.INTEGRA_CONTADOR_SERVICO_SEM_CATALOGO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Serviço do Integra Contador sem catálogo oficial",
        mensagem=(
            "o serviço tem página de especificação, mas o Catálogo de Serviços oficial baixado não o lista: tipo de "
            "caminho e procuração não são confirmados e o motor não os deduz; nada foi enviado"
        ),
        proxima_acao="use ambiente=simulacao; em produção o serviço só abre quando o catálogo oficial o listar",
    ),
    CodigoErro.INTEGRA_CONTADOR_OPERACAO_EM_ABERTO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Operação do Integra Contador sem desfecho",
        mensagem="há operação do mesmo contribuinte e período ainda sem desfecho; nada foi enviado",
        proxima_acao=(
            "reconcilie a operação indicada em `operacao_id` (POST /v1/integra-contador/operacoes/{id}/reconciliar) "
            "antes de enviar outra"
        ),
    ),
    CodigoErro.INTEGRA_CONTADOR_OPERACAO_NAO_ENCONTRADA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=404,
        titulo="Operação do Integra Contador não encontrada",
        mensagem="não há operação com este identificador para este tenant",
        proxima_acao="use o `operacao_id` devolvido pela declaração ou pela geração de guia deste tenant",
    ),
    CodigoErro.INTEGRA_CONTADOR_TIPO_DECLARACAO_DIVERGENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Tipo de declaração divergente da Receita",
        mensagem=(
            "o tipo pedido (original ou retificadora) não confere com o que a Receita já tem para o período; "
            "nada foi enviado"
        ),
        proxima_acao="envie `tipo` igual a `tipo_esperado`; períodos com declaração só aceitam retificadora",
    ),
    CodigoErro.INTEGRA_CONTADOR_CONTRATANTE_DIVERGENTE: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Certificado de outro CNPJ",
        mensagem=(
            "o certificado A1 ativo não é do CNPJ do contratante cadastrado; o Serpro recusaria "
            "(ICGERENCIADOR-016) e cobraria"
        ),
        proxima_acao="ative o e-CNPJ do contratante ou corrija o CNPJ na credencial do Integra Contador",
    ),
    CodigoErro.INTEGRA_CONTADOR_CONFERENCIA_NAO_SUPORTADA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Conferência pela prévia não suportada",
        mensagem="a prévia do Simples não cobre esta declaração com fonte oficial; nada foi enviado",
        proxima_acao=(
            "informe `conferencia.valores` com os valores devidos por código de tributo, ou ajuste a declaração; "
            "o campo `motivo` diz o que falta"
        ),
    ),
    CodigoErro.INTEGRA_CONTADOR_LIMITE_NAO_CONFIGURADO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=403,
        titulo="Teto e orçamento do Integra Contador não definidos",
        mensagem=(
            "em produção cada requisição é cobrada pelo Serpro e o dono ainda não definiu teto e orçamento (D37); "
            "nada foi enviado"
        ),
        proxima_acao=(
            "o dono do tenant define teto de requisições, orçamento e janela em "
            "PUT /v1/me/integra-contador/limites"
        ),
    ),
    CodigoErro.INTEGRA_CONTADOR_LIMITE_EXCEDIDO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=429,
        titulo="Teto ou orçamento do Integra Contador atingido",
        mensagem=(
            "o pedido passaria do teto de requisições ou do orçamento da janela definidos pelo dono; nada foi "
            "enviado"
        ),
        proxima_acao=(
            "espere a próxima janela (GET /v1/integra-contador/consumo) ou o dono amplia o limite em "
            "PUT /v1/me/integra-contador/limites"
        ),
    ),
    CodigoErro.INTEGRA_CONTADOR_PROCURADOR_SEM_TERMO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Procurador sem termo de autorização",
        mensagem=(
            "o pedido é em nome de um procurador que não tem termo de autorização válido neste tenant; o Serpro "
            "recusaria com 403 cobrado, então nada foi enviado"
        ),
        proxima_acao=(
            "o procurador assina o termo de autorização (XMLDSig, A1 ou A3) e ele é enviado em "
            "POST /v1/integra-contador/procuradores/termo; o token vale até a meia-noite do dia seguinte"
        ),
    ),
    CodigoErro.INTEGRA_CONTADOR_TERMO_INVALIDO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Termo de autorização inválido",
        mensagem=(
            "o termo precisa ser o XML assinado em base64, com raiz termoDeAutorizacao "
            "(Autentica Procurador, mensagens 019 e 020); nada foi enviado"
        ),
        proxima_acao="envie o XML assinado pelo procurador, sem alteração, codificado em base64",
    ),
    CodigoErro.DISTRIBUICAO_EM_ESPERA: Definicao(
        origem=OrigemErro.SEFAZ,
        status=429,
        titulo="Distribuição DF-e em espera",
        mensagem="o autorizador mandou esperar antes de uma nova consulta de distribuição",
        proxima_acao=(
            "consulte de novo depois de `proxima_consulta_em`; insistir antes é o que o autorizador "
            "rejeita como consumo indevido (656 na NF-e e no CT-e, 678 no MDF-e)"
        ),
        retryable=True,
    ),
    CodigoErro.DISTRIBUICAO_JA_CONFIGURADA: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Distribuição DF-e já configurada",
        mensagem="o NSU inicial só pode ser informado ou corrigido antes do primeiro documento recebido",
        proxima_acao=(
            "siga com POST /v2/recebidos/sincronizar; um NSU anterior ao atual se busca um a um, com `nsu`"
        ),
    ),
    CodigoErro.LOTE_DFE_INCONSISTENTE: Definicao(
        origem=OrigemErro.SEFAZ,
        status=422,
        titulo="Lote DF-e inconsistente",
        mensagem=(
            "o Ambiente Nacional devolveu um lote que não confere com o pedido (NSU fora do intervalo ou da ordem, "
            "NSU repetido com documentos diferentes, documento da NF-e sem NSU onde o número é necessário, ou mais "
            "NSUs faltando do que um lote comporta); nenhum documento do lote foi gravado"
        ),
        proxima_acao=(
            "não repita em seguida: cada pedido vai ao Ambiente Nacional e arrisca o 656; espere uma hora. Na NF-e, "
            "se o AN passar a responder 656, o controle adota o ultNSU dele e o trecho fica em intervalos_pulados, "
            "a buscar com consNSU. No NSU repetido da NF-e, o detail diz a saída. Se persistir, registre o caso com o "
            "autorizador"
        ),
        retryable=False,
    ),
    CodigoErro.DOCUMENTO_RECEBIDO_NAO_ENCONTRADO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=404,
        titulo="Documento recebido não encontrado",
        mensagem="a chave não consta entre os documentos recebidos (distribuição DF-e) deste tenant",
        proxima_acao=(
            "sincronize a distribuição DF-e do CT-e (POST /v2/recebidos/sincronizar) e confira a chave; "
            "o evento do tomador só existe sobre documento que este tenant recebeu"
        ),
    ),
    CodigoErro.RECEBIDO_SEM_XML_COMPLETO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=409,
        titulo="Documento recebido só como resumo",
        mensagem="só o resumo do documento chegou pela distribuição; não há XML completo nem PDF",
        proxima_acao=(
            "manifeste ciência em POST /v2/recebidos/{chave}/manifestacao e sincronize de novo em "
            "POST /v2/recebidos/sincronizar depois da espera; o Ambiente Nacional só entrega a NF-e "
            "inteira ao destinatário depois da manifestação"
        ),
    ),
    CodigoErro.MANIFESTACAO_RECUSADA: Definicao(
        origem=OrigemErro.SEFAZ,
        status=422,
        titulo="Manifestação recusada pelo Ambiente Nacional",
        mensagem="o Ambiente Nacional recusou a manifestação do destinatário",
        proxima_acao=(
            "leia `cstat` e `motivo`; corrija o pedido (tipo, justificativa, prazo) antes de repetir. "
            "Repetir o mesmo pedido devolve a mesma recusa"
        ),
    ),
    CodigoErro.AUTORIZADOR_RECUSOU: Definicao(
        origem=OrigemErro.SEFAZ,
        status=502,
        titulo="Autorizador recusou o pedido",
        mensagem="o autorizador respondeu e recusou o pedido; nada foi gravado",
        proxima_acao=(
            "não repita o mesmo pedido: confira `motivo` (o que o autorizador devolveu) e corrija a causa "
            "(certificado, CNPJ consultado, ambiente) antes de tentar de novo"
        ),
        retryable=False,
    ),
    CodigoErro.AUTORIZACAO_DE_OUTRO_XML: Definicao(
        origem=OrigemErro.SEFAZ,
        status=409,
        titulo="Chave autorizada para outro XML",
        mensagem=(
            "o autorizador tem esta chave autorizada, mas para um XML que nenhuma tentativa da cadeia de "
            "substituição assinou; nada foi gravado como autorizado"
        ),
        proxima_acao=(
            "não emita de novo com este número: confira no portal do autorizador a nota desta chave e trate o "
            "caso com o suporte; o documento fica como está, com a causa e o protocolo recebido em `rejeicao`"
        ),
        retryable=False,
    ),
    CodigoErro.NFSE_ROTA_INDEFINIDA: Definicao(
        origem=OrigemErro.MUNICIPIO,
        status=422,
        titulo="Rota da NFS-e indefinida",
        mensagem="a rota da NFS-e (nacional ou municipal) não pôde ser decidida para este município",
        proxima_acao=(
            "confirme o parâmetro `aderenteEmissorNacional` do município em fonte oficial e registre "
            "`aderente_confirmado_em` na configuração fiscal"
        ),
    ),
    CodigoErro.NFSE_MUNICIPIO_SEM_REGISTRO: Definicao(
        origem=OrigemErro.MUNICIPIO,
        status=422,
        titulo="Município sem registro de emissão municipal",
        mensagem=(
            "o município não é atendido pelo Emissor Nacional e não tem registro de driver municipal "
            "em `municipios_nfse`; nada foi enviado"
        ),
        proxima_acao=(
            "registre o município (provedor, URL por ambiente e fonte oficial) em "
            "`data/nfse-municipios-abrasf.json` e aplique com `scripts.registrar_municipios_abrasf`, ou "
            "obtenha a Autorização de Uso dos Emissores Públicos para o contribuinte"
        ),
    ),
    CodigoErro.NFSE_PROVEDOR_MUNICIPAL_SEM_DRIVER: Definicao(
        origem=OrigemErro.MUNICIPIO,
        status=422,
        titulo="Provedor municipal sem driver",
        mensagem="o município está registrado com um provedor que não tem driver municipal implementado",
        proxima_acao=(
            "só o ABRASF 2.04 genérico tem driver; outro provedor exige driver próprio com manual e XSD "
            "oficiais. Não repita o pedido"
        ),
    ),
    CodigoErro.NFSE_REGISTRO_MUNICIPAL_INCOMPLETO: Definicao(
        origem=OrigemErro.MUNICIPIO,
        status=422,
        titulo="Registro municipal incompleto",
        mensagem="o registro do município não tem URL de webservice utilizável para o ambiente pedido",
        proxima_acao="registre a URL do ambiente, em https e com fonte oficial do município",
    ),
    CodigoErro.NFSE_REGISTRO_MUNICIPAL_INCOMPATIVEL: Definicao(
        origem=OrigemErro.MUNICIPIO,
        status=422,
        titulo="Registro municipal incompatível com o ABRASF 2.04",
        mensagem="versão, encoding ou namespace do registro diferem do que o driver ABRASF 2.04 implementa",
        proxima_acao="confira o manual do município e corrija o registro; outro leiaute exige outro driver",
    ),
    CodigoErro.NFSE_MUNICIPIO_NAO_HOMOLOGADO: Definicao(
        origem=OrigemErro.MUNICIPIO,
        status=422,
        titulo="Município ainda não homologado",
        mensagem="o registro do município ainda não passou por emissão real; produção recusada",
        proxima_acao=(
            "emita em homologação de ponta a ponta e marque `homologado` no registro antes de produção"
        ),
    ),
    CodigoErro.NFSE_CREDENCIAL_MUNICIPAL_AUSENTE: Definicao(
        origem=OrigemErro.MUNICIPIO,
        status=422,
        titulo="Credencial municipal ausente",
        mensagem="o município exige credencial de webservice e o tenant não tem uma ativa e completa",
        proxima_acao="cadastre a credencial municipal do tenant (usuário e senha do webservice)",
    ),
    CodigoErro.NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO: Definicao(
        origem=OrigemErro.MUNICIPIO,
        status=422,
        titulo="Credencial municipal sem mecanismo de envio",
        mensagem=(
            "o município exige credencial de webservice e o padrão ABRASF 2.04 não define como enviá-la; "
            "nada foi enviado"
        ),
        proxima_acao=(
            "não repita o pedido: o mecanismo precisa ser documentado com fonte oficial do município e "
            "implementado no transporte"
        ),
    ),
    CodigoErro.NFSE_CINDOP_INVALIDO: Definicao(
        origem=OrigemErro.VALIDACAO,
        status=422,
        titulo="Indicador de operação (cIndOp) inválido",
        mensagem=(
            "o `c_ind_op` da configuração fiscal não existe no catálogo do Anexo VII ou não está em "
            "vigência na data da DPS; nada foi assinado nem enviado"
        ),
        proxima_acao=(
            "leia `situacao` e `data_referencia`; troque `c_ind_op` em PUT /v1/me/config-fiscal por um "
            "código vigente do Anexo VII (a tabela antiga vale até 2026-12-06 e a nova desde 2026-12-07). "
            "Repetir o pedido sem mudar a configuração devolve a mesma recusa"
        ),
    ),
}


class ErroDeCliente(Exception):
    """Erro de cliente com código do catálogo.

    Existe para a rota não montar `JSONResponse` à mão: o handler registrado no app converte esta
    exceção em `application/problem+json` com `codigo`, `proxima_acao` e `retryable`.
    """

    def __init__(
        self,
        codigo: CodigoErro,
        *,
        detalhe: str | None = None,
        retry_after: int | None = None,
        **extras: object,
    ) -> None:
        super().__init__(detalhe or definicao(codigo).mensagem)
        #: Segundos do cabeçalho `Retry-After`.
        self.retry_after = retry_after
        self.codigo = codigo
        self.detalhe = detalhe
        self.extras = extras


def proxima_da_consulta(rota: str | None = None) -> str:
    """`CONSULTA_SO_LE`, citando a rota que repete a consulta quando há uma."""
    return CONSULTA_SO_LE if rota is None else f"{CONSULTA_SO_LE} ({rota})"


def consulta_sem_resposta(
    codigo: CodigoErro,
    *,
    detalhe: str | None = None,
    rota: str | None = None,
    retry_after: int | None = None,
    **extras: object,
) -> ErroDeCliente:
    """A consulta de um documento que ficou sem resposta (queda, HTML, circuito, fora do leiaute, SOAP Fault): a nota
    pode estar no autorizador, então `pode_ter_sido_processada` é verdadeiro e a ação é repetir a consulta."""
    return ErroDeCliente(
        codigo,
        detalhe=detalhe,
        retry_after=retry_after,
        pode_ter_sido_processada=True,
        proxima_acao=proxima_da_consulta(rota),
        **extras,
    )


def recusa_de_simulacao(detalhe: str, proxima_acao: str) -> ErroDeCliente:
    """O que só um autorizador faria com um documento de simulação: recusado antes da rede, com a ação que cabe."""
    return ErroDeCliente(
        CodigoErro.DOCUMENTO_DE_SIMULACAO,
        detalhe=detalhe,
        proxima_acao=proxima_acao,
        pode_ter_sido_processada=False,
    )


def definicao(codigo: CodigoErro) -> Definicao:
    return CATALOGO[codigo]


def problema(
    codigo: CodigoErro,
    *,
    detalhe: str | None = None,
    instancia: str | None = None,
    **extras: object,
) -> Problema:
    """Monta o `Problema` do código, com `codigo` e `proxima_acao` no corpo.

    `detalhe` sobrescreve a mensagem padrão quando o caso concreto tem informação útil (por exemplo,
    quais escopos a chave tem). O `codigo` **nunca** muda por causa disso.
    """
    item = definicao(codigo)
    # O caso concreto pode dizer que repetir é seguro onde o código, em geral, não é (o SOAP Fault de uma consulta, que
    # só lê, sob `AUTORIZADOR_RECUSOU`).
    retryable = bool(extras.pop("retryable", item.retryable))
    campos: dict[str, object] = {
        "codigo": str(codigo),
        "proxima_acao": item.proxima_acao,
        **extras,
    }
    return Problema(
        titulo=item.titulo,
        status=item.status,
        detalhe=detalhe or item.mensagem,
        tipo=f"{BASE_URI}/{str(codigo).lower().replace('_', '-')}",
        origem=item.origem,
        retryable=retryable,
        instancia=instancia,
        extras=campos,
    )


__all__ = [
    "CATALOGO",
    "CONSULTA_SO_LE",
    "LEITURA_SO_LE",
    "CodigoErro",
    "Definicao",
    "ErroDeCliente",
    "OrigemErro",
    "consulta_sem_resposta",
    "proxima_da_consulta",
]
