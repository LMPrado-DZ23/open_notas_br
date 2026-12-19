/**
 * Cliente TypeScript do open_notas_br — **somente rotas que existem**.
 *
 * Regra de honestidade: se a rota não existe na API, este arquivo não tem o método. Não há
 * `emitirNfce`, `cartaCorrecao`, `inutilizar` nem `manifestar` porque não há endpoint para eles; um método
 * que sempre lança erro só transfere a mentira para o autocomplete do ERP.
 *
 * O que este cliente cobre hoje:
 * - tenant, configuração fiscal e certificado A1;
 * - venda paga → NFS-e pelo conector DZ23 (idempotente por `evento_id`);
 * - emissão direta de NFS-e, consulta, cancelamento, representação (PDF) e DANFSe;
 * - NF-e modelo 55: gerar, **emitir** (normal, SVC-AN/SVC-RS e EPEC), status do serviço, situação por chave,
 *   reconciliação, recibo e DANFE;
 * - contingência (NF-e, NFC-e e MDF-e): listar, consultar, transmitir depois com a mesma chave, reenviar EPEC e
 *   imprimir em contingência (`/v1/contingencia`);
 * - BP-e modelo 63 (`/v1/bpe`): emitir (normal ou contingência off-line), consultar, status e eventos;
 * - BP-e TM (`/v1/bpe-tm`) e BP-e TA (`/v1/bpe-ta`): as mesmas operações, com o leiaute e o serviço de cada uma;
 * - erro tipado com `codigo` estável (o ERP compara código, nunca mensagem).
 *
 * O contrato completo está em `docs/integrations/dz23.md`.
 */

/** Resultado de `POST /v1/nfe/emitir`. `autorizada` só é `true` com protocolo do autorizador. */
export interface NfeEmitida {
  chave: string;
  numero: number;
  serie: number;
  cstat: string;
  autorizada: boolean;
  protocolo: string | null;
  recibo: string | null;
  motivo: string | null;
  xml_autorizado: string | null;
  ja_existia: boolean;
  /** Presente quando a emissão foi em contingência (tpEmis 4, 6, 7 ou 9). */
  contingencia?: Contingencia | null;
}

/** Estado da contingência de um documento (`GET /v1/contingencia/{chave}`). Não é prova de autorização. */
export interface Contingencia {
  chave: string;
  modelo: string;
  tp_emis: string;
  modalidade: string;
  autorizador: string;
  status: "pendente" | "autorizada" | "rejeitada" | "sem_confirmacao" | "epec_recusado";
  dh_cont: string | null;
  justificativa: string | null;
  emitido_em: string;
  prazo_transmissao: string | null;
  prazo_regra: string;
  fora_do_prazo: boolean;
  tentativas: number;
  ultimo_cstat: string | null;
  ultimo_motivo: string | null;
  transmitido_em: string | null;
  autorizado_em: string | null;
  epec_cstat: string | null;
  epec_motivo: string | null;
  epec_protocolo: string | null;
  epec_registrado_em: string | null;
  fonte: string;
}

/** `POST /v1/contingencia/{chave}/transmitir`. `autorizado` só com protocolo gravado. */
export interface TransmissaoContingencia {
  contingencia: Contingencia;
  cstat: string;
  motivo: string | null;
  protocolo: string | null;
  autorizado: boolean;
  ja_autorizado: boolean;
}

/** `GET /v1/nfe/status`. */
export interface NfeStatus {
  uf: string;
  ambiente: string;
  cstat: string;
  motivo: string | null;
  circuito: string;
  observacao: string;
}

/** `GET /v1/nfe/{chave}/situacao`. */
export interface NfeSituacao {
  chave: string;
  cstat: string;
  motivo: string | null;
  autorizada: boolean;
  protocolo: string | null;
}

/** `POST /v1/nfe/{chave}/reconciliar`. */
export interface NfeReconciliacao extends NfeSituacao {
  xml_autorizado: string | null;
  documento_autorizado: boolean;
}

/** `POST /v1/nfe/recibos/{recibo}`. */
export interface NfeRecibo {
  recibo: string;
  cstat: string;
  motivo: string | null;
  processado: boolean;
  em_processamento: boolean;
  autorizadas: number;
  documentos_atualizados: number;
  chaves: string[];
}

/** Código do catálogo de erros: causa (`mensagem`), ação (`proxima_acao`) e se adianta repetir. */
export interface ErroCatalogo {
  codigo: string;
  status: number;
  titulo: string;
  mensagem: string;
  proxima_acao: string;
  retryable: boolean;
  origem: string;
}

/** Roteiro de credenciamento de uma UF para um documento. `conferido: false` = roteiro genérico. */
export interface RoteiroCredenciamento {
  uf: string;
  documento: string;
  status: string;
  conferido: boolean;
  exige_acao_da_software_house: boolean;
  credenciamento: string | null;
  homologacao_separada: boolean | null;
  onde_gerar_csc: string | null;
  passos: Array<{ titulo: string; detalhe: string | null }>;
  observacoes: string[];
}

/** Município do padrão nacional da NFS-e, com adesão e população. */
export interface MunicipioNfse {
  uf: string;
  municipio: string;
  cnpj: string;
  status_convenio: string;
  atende_padrao_nacional: boolean;
  populacao: number | null;
  inicio_vigencia: string;
}

/** Resultado de uma manifestação registrada. */
/** Evento da reforma (IBS/CBS) registrado no autorizador. */
export interface EventoRtcRegistrado {
  chave: string;
  tipo_evento: string;
  descricao: string;
  sequencia: number;
  cstat: string;
  motivo: string | null;
  protocolo: string | null;
  ja_estava_registrado: boolean;
}

export interface ManifestacaoRegistrada {
  chave: string;
  tipo_evento: string;
  descricao: string;
  sequencia: number;
  cstat: string;
  motivo: string | null;
  protocolo: string | null;
  ja_estava_registrada: boolean;
}

/** Documento recebido por distribuição DF-e. */
export interface DocumentoRecebido {
  nsu: string;
  schema: string;
  chave: string | null;
  recebido_em: string;
  xml: string;
}

/** Resultado da simulação: valores por item, totais e o critério de arredondamento. */
/** Resposta de `POST /v1/tributario/simples/apuracao`: o essencial; o OpenAPI traz todos os campos. */
export interface ApuracaoSimples {
  competencia: string;
  /** `calculada` ou `pendente` (totais nulos). */
  situacao: string;
  valor_devido: string | null;
  valor_suspenso: string | null;
  total_por_tributo: { tributo: string; devido: string; suspenso: string }[];
  pendencias: {
    codigo: string;
    motivo: string;
    estabelecimento: string;
  }[];
  avisos: string[];
  versao_regra: string;
  [campo: string]: unknown;
}

/** Resposta de `POST /v1/tributario/simples/previa`: valores em texto decimal, nunca number. */
export interface PreviaSimples {
  anexo: string;
  competencia: string;
  rbt12: string;
  receita_mes: string;
  faixa: {
    numero: number;
    de: string;
    ate: string;
    aliquota_nominal: string;
    valor_a_deduzir: string;
    texto_original: string[];
  };
  /** Alíquota efetiva da faixa (LC 123/2006, art. 18, §1º-A); pode diferir da aplicada. */
  aliquota_efetiva: string;
  aliquota_efetiva_exata: string;
  /** Soma dos percentuais efetivos dos tributos no DAS: a que multiplica a receita. */
  aliquota_aplicada: string;
  aliquota_aplicada_exata: string;
  valor_devido: string;
  partilha: Array<{
    tributo: string;
    percentual: string;
    valor_exato: string;
    valor: string;
    ajuste_residuo: string;
  }>;
  passos: string[];
  formula: string;
  fonte_formula: string;
  regra_arredondamento: string;
  versao_regra: string;
  vigencia_inicio: string;
  vigencia_fim_exclusivo: string;
  fontes: Array<{ documento: string; referencia: string; arquivo: string; sha256: string }>;
}

/** Resposta de `POST /v1/tributario/regime/calcular`: valores em texto decimal, nunca number. */
export interface CalculoPorRegime {
  regime: "simples_nacional" | "mei" | "lucro_presumido" | "lucro_real";
  tributos: Array<{
    tributo: string;
    situacao: "calculado" | "pendente" | "nao_aplicavel";
    base: string | null;
    aliquota: string | null;
    reducao_base: string | null;
    valor: string | null;
    fundamento: string;
    passos: string[];
    detalhes: Record<string, string>;
    motivo: string | null;
    fonte_faltante: string | null;
    fontes: Array<{ documento: string; arquivo: string; sha256: string }>;
  }>;
  grupos_nfe: Record<string, Record<string, unknown>> | null;
  versao_regra: string;
  regra_arredondamento: string;
}

export interface SimulacaoDocumento {
  itens: Array<{
    descricao: string | null;
    quantidade: string;
    valor_unitario: string;
    valor_total: string;
    base: string;
    tributos: Array<{ tributo: string; base: string; aliquota: string; valor: string; modo: string }>;
    total_tributos: string;
  }>;
  valor_produtos: string;
  total_tributos: string;
  total_documento: string;
  memoria: Record<string, string>;
}

/** Memória de cálculo devolvida pela API: valor, casas e o critério de arredondamento. */
export interface CalculoTributo {
  tributo: string;
  base: string;
  aliquota: string;
  valor: string;
  casas: number;
  modo: string;
  fonte_casas: string;
  fonte_modo: string;
}

/** Desfecho de uma inutilização de numeração. `homologada` só é `true` com cStat 102. */
export interface NfeInutilizacao {
  cuf: string;
  ano: string;
  serie: string;
  numero_inicial: string;
  numero_final: string;
  cstat: string | null;
  motivo: string | null;
  protocolo: string | null;
  homologada: boolean;
}

/** Desfecho de um evento de NF-e (cancelamento ou carta de correção). */
export interface NfeEvento {
  chave: string;
  tipo_evento: string;
  sequencia: number;
  cstat: string;
  motivo: string | null;
  protocolo: string | null;
  /** `true` quando o evento está registrado — inclusive no caso de duplicidade (cStat 573). */
  registrado: boolean;
  ja_estava_registrado: boolean;
  /**
   * `true` quando o cancelamento voltou 573 e a consulta de situação não trouxe a prova do evento: a nota ainda
   * não está marcada como cancelada. Repita o pedido para consultar de novo.
   */
  cancelamento_a_confirmar?: boolean;
}

/**
 * `POST /v1/nfce/{chave}/cancelamento-substituicao` — desfecho do evento 110112 (NT 2018.004).
 *
 * `cstat` é o literal da autoridade. `ja_estava_registrado: true` = nada foi enviado agora (repetição ou 573).
 */
export interface NfceCancelamentoSubstituicao {
  chave: string;
  chave_substituta: string;
  tipo_evento: string;
  sequencia: number;
  cstat: string;
  motivo: string | null;
  protocolo: string | null;
  registrado: boolean;
  ja_estava_registrado: boolean;
}

/** `GET /v1/nfce/epec/servicos` — um serviço do EPEC da NFC-e (SEFAZ-SP), sem consultar a SEFAZ. */
export interface ServicoEpecNfce {
  servico: string;
  ambiente: "producao" | "homologacao";
  uf: string;
  /** Exatamente como está na página oficial da SEFAZ-SP. */
  url_na_fonte: string;
  /** `false`: o motor recusa usar o serviço; `pendencias` diz por quê. */
  utilizavel: boolean;
  pendencias: string[];
}

/** Página da lista de notas emitidas. `proxima_pagina` é cursor opaco. */
export interface ListaDocumentos {
  itens: Array<{
    chave: string | null;
    numero: string | null;
    serie: string | null;
    cstat: string | null;
    motivo: string | null;
    protocolo: string | null;
    autorizado: boolean;
    criado_em: string;
  }>;
  proxima_pagina: string | null;
}

/** Códigos estáveis do catálogo de erros. Comparar `codigo`, nunca `message`. */
export type CodigoErro =
  | "ALIQUOTA_INFORMADA_NAO_ENCONTRADA"
  | "ALIQUOTA_ISS_AUSENTE"
  | "ALIQUOTA_REFERENCIA_AUSENTE"
  | "ALIQUOTA_REFERENCIA_OFICIAL_VIGENTE"
  | "AMBIENTE_PRODUCAO_NAO_HABILITADO"
  | "APURACAO_PENDENTE"
  | "AUTORIZADOR_INACESSIVEL"
  | "AUTORIZADOR_RECUSOU"
  | "AUTORIZADOR_TIMEOUT"
  | "CALCULO_TRIBUTARIO_INVALIDO"
  | "CANCELAMENTO_NFCE_CONFLITO"
  | "CAPACIDADE_INDISPONIVEL"
  | "CERTIFICADO_AUSENTE"
  | "CSC_AUSENTE"
  | "CERTIFICADO_CNPJ_BASE_DIVERGENTE"
  | "CERTIFICADO_CPF_DIVERGENTE"
  | "CNPJ_ALFANUMERICO_NAO_ACEITO"
  | "CERTIFICADO_VENCIDO"
  | "CERTIFICADO_AMBIGUO"
  | "CERTIFICADO_CADEIA_INVALIDA"
  | "CERTIFICADO_REVOGADO"
  | "CONTINGENCIA_NAO_SUPORTADA"
  | "COTA_EXCEDIDA"
  | "DISTRIBUICAO_EM_ESPERA"
  | "LOTE_DFE_INCONSISTENTE"
  | "MANIFESTACAO_RECUSADA"
  | "RECEBIDO_SEM_XML_COMPLETO"
  | "DOCUMENTO_RECEBIDO_NAO_ENCONTRADO"
  | "NFSE_ROTA_INDEFINIDA"
  | "NFSE_MUNICIPIO_SEM_REGISTRO"
  | "NFSE_PROVEDOR_MUNICIPAL_SEM_DRIVER"
  | "NFSE_REGISTRO_MUNICIPAL_INCOMPLETO"
  | "NFSE_REGISTRO_MUNICIPAL_INCOMPATIVEL"
  | "NFSE_MUNICIPIO_NAO_HOMOLOGADO"
  | "NFSE_CREDENCIAL_MUNICIPAL_AUSENTE"
  | "NFSE_CREDENCIAL_MUNICIPAL_SEM_MECANISMO"
  | "NFSE_CINDOP_INVALIDO"
  | "DOCUMENTO_NAO_ENCONTRADO"
  | "DOCUMENTO_SEM_XML_AUTORIZADO"
  | "ENTREGA_NAO_ENCONTRADA"
  | "ESCOPO_INSUFICIENTE"
  | "EMITENTE_CPF_NAO_CADASTRADO"
  | "EMITENTE_CPF_NAO_SUPORTADO"
  | "SERIE_DO_PRODUTOR_EM_USO"
  | "EVENTO_FORA_DO_PRAZO"
  | "EVENTO_INEXISTENTE_NO_MODELO"
  | "EVENTO_NAO_ENCONTRADO"
  | "EVENTO_NAO_PERMITIDO_NO_ESTADO"
  | "EVENTO_SEQUENCIA_EM_USO"
  | "IDEMPOTENCIA_CABECALHO_DIVERGENTE"
  | "IDEMPOTENCIA_CONFLITO"
  | "IDEMPOTENCIA_EM_ANDAMENTO"
  | "LIMITADOR_INDISPONIVEL"
  | "MODELO_SEM_MOTOR"
  | "MUNICIPIO_NAO_ADERENTE"
  | "NFCE_NAO_SUPORTADA"
  | "NFE_REFORMA_SEM_FONTE"
  | "NUMERO_EM_USO"
  | "PEDIDO_INVALIDO"
  | "REGRA_LEIAUTE"
  | "REPRESENTACAO_BLOQUEADA"
  | "SIMPLES_DIVERGENCIA_DE_FONTES"
  | "SIMPLES_NAO_SUPORTADO"
  | "SIMPLES_SEM_TABELA_VIGENTE"
  | "SIMULACAO_FISCAL_DESABILITADA"
  | "TENTATIVA_ANTERIOR_NAO_FINAL"
  | "TOTAL_DIVERGENTE"
  | "TRANSMISSAO_NAO_DISPONIVEL"
  | "TRIBUTO_INCONSISTENTE"
  | "TRIBUTO_NAO_SUPORTADO"
  | "VENDA_NAO_ENCONTRADA"
  | "CSRT_LIMITE_DA_UF"
  | "EXPORTACAO_NAO_ENCONTRADA"
  | "EXPORTACAO_LIMITE"
  | "EXPORTACAO_NAO_CONCLUIDA"
  | "EXPORTACAO_EXPIRADA"
  | "EXPORTACAO_FORA_DA_DELEGACAO"
  | "INTEGRA_CONTADOR_CREDENCIAL_AUSENTE"
  | "INTEGRA_CONTADOR_CREDENCIAL_INVALIDA"
  | "INTEGRA_CONTADOR_CREDENCIAL_ILEGIVEL"
  | "INTEGRA_CONTADOR_ENTRADA_INVALIDA"
  | "INTEGRA_CONTADOR_ACESSO_NEGADO"
  | "INTEGRA_CONTADOR_PROCURACAO_AUSENTE"
  | "INTEGRA_CONTADOR_RECUSA_SERPRO"
  | "INTEGRA_CONTADOR_INACESSIVEL"
  | "INTEGRA_CONTADOR_RESULTADO_INDETERMINADO"
  | "INTEGRA_CONTADOR_TRANSMISSAO_DESLIGADA"
  | "INTEGRA_CONTADOR_CONFIRMACAO_AUSENTE"
  | "INTEGRA_CONTADOR_CIENCIA_NAO_CONFIRMADA"
  | "INTEGRA_CONTADOR_SERVICO_SEM_CATALOGO"
  | "INTEGRA_CONTADOR_OPERACAO_EM_ABERTO"
  | "INTEGRA_CONTADOR_OPERACAO_NAO_ENCONTRADA"
  | "INTEGRA_CONTADOR_TIPO_DECLARACAO_DIVERGENTE"
  | "INTEGRA_CONTADOR_CONTRATANTE_DIVERGENTE"
  | "INTEGRA_CONTADOR_CONFERENCIA_NAO_SUPORTADA"
  | "INTEGRA_CONTADOR_LIMITE_NAO_CONFIGURADO"
  | "INTEGRA_CONTADOR_LIMITE_EXCEDIDO"
  | "INTEGRA_CONTADOR_PROCURADOR_SEM_TERMO"
  | "INTEGRA_CONTADOR_TERMO_INVALIDO";

/** Integra Contador (ADR 0042): ambiente do simulador em processo ou do gateway do Serpro. */
export type AmbienteIntegra = "simulacao" | "producao";

/** `CredencialOut` — só se está configurada e de qual contratante; o segredo nunca volta. */
export interface CredencialIntegra {
  configurada: boolean;
  contratante_cnpj: string | null;
  atualizada_em: string | null;
}

/** `ConsultaOut` — `dados` é o objeto oficial do serviço, decodificado. */
export interface ConsultaIntegra {
  ambiente: AmbienteIntegra;
  id_servico: string;
  mensagens: { codigo: string; texto: string }[];
  dados: unknown;
  resposta_sha256: string;
}

/** `OperacaoOut` — declaração ou guia, com a situação e a prova (corpo da Receita como chegou). */
export interface OperacaoIntegra {
  operacao_id: string;
  situacao: "enviando" | "concluida" | "recusada" | "nao_enviada" | "indeterminada";
  ambiente: AmbienteIntegra;
  id_servico: string;
  contribuinte: string;
  periodo_apuracao: string | null;
  numero_declaracao: string | null;
  numero_das: string | null;
  http_status: number | null;
  codigo_erro: string | null;
  mensagens: { codigo: string; texto: string }[];
  dados: unknown;
  confirmado_em: string | null;
  concluido_em: string | null;
  prova: { sha256: string; corpo: string } | null;
  aviso: string | null;
}

/**
 * `DeclaracaoIn` do PGDAS-D. `declaracao` segue o objeto oficial (camelCase, sem `tipoDeclaracao`);
 * `conferencia` tem `previa` (rbt12 e anexo por atividade) **ou** `valores` (por código de tributo).
 * Para transmitir, `confirmacao` repete o CNPJ e o período.
 */
export interface DeclaracaoPgdasd {
  ambiente: AmbienteIntegra;
  contribuinte: string;
  periodo_apuracao: string;
  tipo: "original" | "retificadora";
  declaracao: Record<string, unknown>;
  conferencia:
    | { previa: { rbt12: string; anexos: Record<string, "I" | "II" | "III" | "IV" | "V"> } }
    | { valores: { codigoTributo: number; valor: string }[] };
  confirmacao?: { contribuinte: string; periodo_apuracao: string };
}

/** `DasIn` — DAS mensal, de cobrança, de processo ou avulso. */
export interface DasPgdasd {
  ambiente: AmbienteIntegra;
  contribuinte: string;
  tipo: "mensal" | "cobranca" | "processo" | "avulso";
  periodo_apuracao?: string;
  data_consolidacao?: string;
  numero_processo?: number;
  tributos?: { codigo: number; valor: string; codMunicipio?: number; uf?: string }[];
  prorrogacao_especial?: number;
}

/** `LimitesIn`/`LimitesOut` — teto de requisições e orçamento por janela em produção (D37, só o dono). */
export interface LimitesIntegra {
  janela: "dia" | "mes";
  teto_requisicoes: number;
  orcamento_centavos: number;
  aviso_percentual?: number;
}

/** `ConsumoOut` — uso da janela atual; `preco_centavos` é o preço estimado por tipo de caminho. */
export interface ConsumoIntegra {
  configurado: boolean;
  inicio_janela: string | null;
  requisicoes: number;
  custo_centavos: number;
  teto_requisicoes: number | null;
  orcamento_centavos: number | null;
  aviso: string | null;
  preco_centavos: Record<string, number>;
}

/**
 * Pedido de serviço pelas rotas genéricas: `servico` é o idServico do catálogo e os demais campos são os do
 * `dados` da página oficial (por exemplo `{ servico: "CONSULTAROPCAOREGIME103", anoCalendario: 2027 }`).
 */
export type PedidoServicoIntegra = { servico: string } & Record<string, unknown>;

/** `ConsultaIn` — `autor` é o procurador (exige termo enviado antes). */
export interface ConsultaServicoIntegra {
  ambiente: AmbienteIntegra;
  contribuinte: string;
  autor?: string;
  pedido: PedidoServicoIntegra;
}

/** `TransmissaoIn` — declaração ou opção; `confirmacao.referencia` repete o ano ou o período do pedido. */
export interface TransmissaoIntegra extends ConsultaServicoIntegra {
  confirmacao?: { contribuinte: string; referencia: string };
}

/** Modelos com motor no contrato v2; o que cada um faz está em `GET /v2/capacidades`. */
export type ModeloV2 =
  | "nfe"
  | "nfce"
  | "nfse-nacional"
  | "cte"
  | "cteos"
  | "cte-simplificado"
  | "mdfe"
  | "nfcom"
  | "nfag"
  | "nfgas"
  | "nf3e"
  | "dce"
  | "bpe"
  | "bpe-tm"
  | "bpe-ta";

/** Documento do contrato v2: o mesmo envelope para todo modelo (`/v2/{modelo}/documentos`). */
export interface DocumentoV2 {
  modelo: string;
  referencia: string;
  estado:
    | "recebido"
    | "processando"
    | "autorizado"
    | "rejeitado"
    | "denegado"
    | "em_contingencia"
    | "cancelamento_pendente"
    | "cancelado"
    | "encerrado"
    | "situacao_incerta"
    | "erro_envio";
  ja_existia: boolean;
  ambiente: string;
  autoridade: "sefaz" | "sefin_nacional" | "simulador";
  numero: number | null;
  serie: number | null;
  chave: string | null;
  /** Campo ausente é `null`. A NFS-e não tem `nProt`: traz `nNFSe` e `dhProc`. */
  prova: Record<string, string | null>;
  /** `cStat` e `xMotivo` literais da autoridade. */
  rejeicao: Record<string, unknown> | null;
  leiaute: Record<string, string>;
  calculo: Record<string, unknown>;
  substitui_referencia: string | null;
  sequencia_aviso: number;
}

/** Evento do contrato v2 (cancelamento, carta de correção, encerramento...). */
export interface EventoV2 {
  tipo: string;
  idempotencia: string;
  estado: "registrado" | "rejeitado" | "situacao_incerta" | "nao_registrado";
  ja_existia: boolean;
  sequencia: number | null;
  prova_evento: Record<string, string | null>;
  rejeicao: Record<string, unknown> | null;
}

/** `VendaOut` — a venda, a regra que decidiu e o documento pedido (`/v2/vendas`). */
export interface Venda {
  referencia: string;
  estado: "aguardando_gatilho" | "sem_regra" | "documento_solicitado";
  ja_existia: boolean;
  gatilho: string | null;
  regra: Record<string, unknown> | null;
  regras_versao: number | null;
  pagamento_confirmado_em: string | null;
  documento: {
    modelo: "nfe" | "nfce" | "nfse";
    referencia: string;
    estado: string;
    chave: string | null;
    numero: number | null;
    serie: number | null;
  } | null;
}

/** Um item do `GET /v2/preflight`: `bloqueia` decide se a empresa está pronta para emitir. */
export interface ItemPreflight {
  item: string;
  situacao: "ok" | "falta" | "pendente_confirmacao_oficial" | "acao_externa" | "opcional" | "nao_se_aplica";
  bloqueia: boolean;
  detalhe: string;
  dependencia: string | null;
  fonte: string | null;
}

/** Ambiente do contrato v2 para documentos recebidos (não há simulação de distribuição). */
export type AmbienteRecebido = "homologacao" | "producao";
/**
 * Modelos com motor de distribuição em `/v2/recebidos` (outro modelo é 501 `MODELO_SEM_MOTOR`). O CT-e OS (modelo
 * 67) que vier na distribuição do CT-e entra como `cte`.
 */
export type ModeloRecebido = "nfe" | "mdfe" | "cte";
/** Sigla da UF (tabela do IBGE): `cUFAutor` do pedido de distribuição do CT-e. */
export type UfAutor =
  | "AC" | "AL" | "AM" | "AP" | "BA" | "CE" | "DF" | "ES" | "GO" | "MA" | "MG" | "MS" | "MT" | "PA"
  | "PB" | "PE" | "PI" | "PR" | "RJ" | "RN" | "RO" | "RR" | "RS" | "SC" | "SE" | "SP" | "TO";
export type ManifestacaoRecebido = "ciencia" | "confirmacao" | "desconhecimento" | "nao_realizada";

/** `RecebidoOut` — um documento recebido, um por chave (`GET /v2/recebidos`). */
export interface Recebido {
  modelo: string;
  direcao: "recebido" | "tomado";
  chave: string;
  /** Último NSU que alterou o documento (resumo, nota completa ou evento). */
  nsu: string;
  ambiente: AmbienteRecebido;
  interessado: string;
  /** `resumo` só existe na NF-e antes da ciência; o MDF-e e o CT-e chegam sempre `completo`. */
  tipo: "resumo" | "completo";
  situacao: "autorizada" | "denegada" | "cancelada";
  emitente: { documento: string | null; nome: string | null };
  emissao: string | null;
  /** `vNF` na NF-e; `vCarga` (valor da carga) no MDF-e; `vTPrest` (valor da prestação) no CT-e e no CT-e OS. */
  valor_cents: number | null;
  protocolo: string | null;
  autorizado_em: string | null;
  /** Só NF-e: o MDF-e e o CT-e não têm manifestação do destinatário. */
  manifestacao: ManifestacaoRecebido | null;
  manifestacao_em: string | null;
  /** XML e PDF só existem com `true` (na NF-e, depois da ciência e da sincronização seguinte). */
  xml_completo: boolean;
}

/** `RecebidoDetalheOut` — o recebido com os eventos distribuídos para a chave. */
export interface RecebidoDetalhe extends Recebido {
  eventos: Array<{
    nsu: string;
    tipo_evento: string;
    descricao: string | null;
    sequencia: number;
    autor: string;
    ocorrido_em: string;
    protocolo: string | null;
    registrado: boolean;
  }>;
}

/** `SincronizacaoOut` — o que um lote da distribuição gravou. */
export interface SincronizacaoRecebidos {
  modelo: string;
  ambiente: AmbienteRecebido;
  interessado: string;
  modo: "distNSU" | "consNSU";
  cstat: string;
  motivo: string | null;
  ultimo_nsu: string;
  max_nsu: string;
  nsus_gravados: number;
  nsus_repetidos: number;
  nsus_recusados: string[];
  documentos_novos: number;
  documentos_atualizados: number;
  lacunas: string[];
  /** Antes disto o Ambiente Nacional não deve ser consultado (429 `DISTRIBUICAO_EM_ESPERA`). */
  proxima_consulta_em: string | null;
  motivo_espera: "sem_documentos" | "consumo_indevido" | null;
  deve_continuar: boolean;
}

/**
 * Corpo do webhook `recebido.novo`: um por documento novo da distribuição (nunca por atualização ou repetição).
 * Sem XML nem emitente: consulte `GET /v2/recebidos/{chave}` para o resto.
 */
export interface AvisoRecebidoNovo {
  chave: string;
  modelo: ModeloRecebido;
  direcao: "recebido" | "tomado";
  ambiente: AmbienteRecebido;
  interessado: string;
  tipo: "resumo" | "completo";
  ocorrido_em: string;
}

/** Desambiguação de uma chave recebida em mais de um ambiente ou por mais de um CNPJ. */
export interface EscopoRecebido {
  ambiente?: AmbienteRecebido;
  interessado?: string;
}

/** Corpo `application/problem+json` devolvido pela API. */
export interface Problema {
  type: string;
  title: string;
  status: number;
  detail: string;
  origem?: string;
  retryable?: boolean;
  /** Presente nos erros do catálogo. */
  codigo?: CodigoErro;
  /** O que fazer sem abrir o código. */
  proxima_acao?: string;
  [extra: string]: unknown;
}

/** `BPeOut` — BP-e gravado (`/v1/bpe`): `autorizado` só com protocolo de 15 dígitos e `bpeProc`, e sem
 * cancelamento nem substituição; `cstat` é sempre o do autorizador (vazio sem resposta). */
export interface BPeOut {
  chave: string;
  numero: number;
  serie: number;
  ambiente: string;
  /** 1 normal, 2 contingência off-line (transmitida depois por `/v1/contingencia/{chave}/transmitir`). */
  tp_emis: string;
  cstat: string;
  motivo?: string | null;
  protocolo?: string | null;
  autorizado: boolean;
  cancelado: boolean;
  /** A consulta deu a situação 102 (substituição homologada, MOC BP-e §4.2): o bilhete não vale mais. */
  substituido: boolean;
  proxima_acao?: string | null;
  /** Repetição da mesma `Idempotency-Key` com o mesmo corpo: é o bilhete já gravado, nada foi reenviado. */
  ja_existia?: boolean;
}

/** `EventoBPeOut` — evento do BP-e; `comprovado` só com `procEventoBPe` gravado (o aceite por 631 não tem). */
export interface EventoBPeOut {
  chave: string;
  tipo_evento: string;
  sequencia: number;
  cstat: string | null;
  motivo: string | null;
  protocolo: string | null;
  aceito: boolean;
  duplicado: boolean;
  comprovado: boolean;
}

/** Tipos de evento do BP-e que o motor transmite (MOC BP-e 1.00b §7; NTs 2020.001 §1, 2026.001 §3 e §4 e
 * 2026.004 v1.02 §6). */
export type TipoEventoBPe =
  | "cancelamento"
  | "nao_embarque"
  | "alteracao_poltrona"
  | "excesso_bagagem"
  | "vinculacao_pagamento"
  | "cancelamento_vinculacao"
  | "fornecimento_nao_realizado";

/** Variantes do modelo 63 com rota própria: BP-e TM (transporte metropolitano) e BP-e TA (transporte aéreo). */
export type VarianteBPe = "bpe-tm" | "bpe-ta";

/** Exportação de XML em lote (ADR 0025): o que pedir. Período pela data de emissão, com fuso. */
export interface PedidoExportacao {
  inicio: string;
  fim: string;
  documentos?: Array<"nfe" | "nfce" | "nfse" | "cte" | "cteos" | "mdfe">;
  direcoes?: Array<"emitidos" | "recebidos">;
  situacoes?: Array<"autorizado" | "cancelado" | "denegado" | "rejeitado" | "pendente">;
  incluir_eventos?: boolean;
}

/** `ExportacaoOut` — estado, progresso, contagem do manifesto e, pronto, o arquivo (tamanho e SHA-256). */
export interface Exportacao {
  id: string;
  estado: "pendente" | "processando" | "concluida" | "falhou" | "cancelada" | "expirada";
  etapa: "coleta" | "montagem" | "fim";
  solicitante: string;
  acesso_delegado: boolean;
  inicio: string;
  fim: string;
  documentos: string[];
  direcoes: string[];
  situacoes: string[];
  incluir_eventos: boolean;
  corte_em: string;
  criada_em: string;
  progresso: { total_itens: number; itens_processados: number };
  tentativas: number;
  erro?: string | null;
  contagem?: Record<string, unknown> | null;
  arquivo?: { bytes: number; sha256: string; partes: number; download: string } | null;
  concluida_em?: string | null;
  expira_em?: string | null;
}

/** Erro de cliente com status e código preservados. `retryable=false` significa: não insista. */
export class ErroApi extends Error {
  readonly status: number;
  readonly codigo: CodigoErro | undefined;
  readonly proximaAcao: string | undefined;
  readonly retryable: boolean;
  readonly problema: Problema;

  constructor(problema: Problema) {
    super(problema.detail ?? problema.title ?? `HTTP ${problema.status}`);
    this.name = "ErroApi";
    this.status = problema.status;
    this.codigo = problema.codigo;
    this.proximaAcao = problema.proxima_acao;
    this.retryable = problema.retryable ?? problema.status >= 500;
    this.problema = problema;
  }
}

export interface TenantCriado {
  id: string;
  slug: string;
  nome: string;
  status: string;
  email_contato?: string | null;
  api_key_prefix: string;
  webhook_url?: string | null;
  created_at: string;
  /** Aparece **uma vez**, na criação. */
  api_key: string;
  /** Segredo do HMAC do webhook. */
  webhook_secret?: string | null;
}

export interface ConfigFiscal {
  municipio_ibge: string;
  uf: string;
  ambiente: "homologacao" | "producao";
  codigo_tributacao_nacional: string;
  serie_dps: string;
  aliquota_iss: number;
  simples_nacional?: boolean;
}

/** Alíquotas de IBS/CBS que o contribuinte informa para um ano sem referência oficial (frações 0..1). */
export interface AliquotaIbsCbsIn {
  aliquota_cbs: string | number;
  aliquota_ibs: string | number;
  /** Ato ou norma que sustenta as alíquotas. Obrigatório. */
  fonte_ato: string;
}

export interface AliquotaIbsCbs {
  ano: number;
  aliquota_cbs: string;
  aliquota_ibs: string;
  fonte_ato: string;
  /** Prefixo da API key que gravou por último. */
  informado_por: string;
  /** O ano ganhou referência oficial depois da gravação: a apuração usa a oficial. */
  ignorada_pela_referencia_oficial: boolean;
  created_at: string;
  updated_at: string;
}

export interface Certificado {
  id: string;
  apelido?: string | null;
  valido_de?: string | null;
  valido_ate?: string | null;
  ativo?: boolean;
}

export interface VendaDz23 {
  evento_id: string;
  valor: number;
  descricao: string;
  competencia?: string;
  cliente?: { nome?: string; documento?: string; email?: string };
  pedido_id?: string;
}

export interface Emissao {
  valor: number;
  descricao: string;
  competencia?: string;
  tomador_documento?: string;
  tomador_nome?: string;
  tomador_email?: string;
  referencia_externa?: string;
  ambiente?: "homologacao" | "producao";
  municipio_ibge?: string;
  idempotency_key?: string;
  /** Grupos da NT 009 (DPS nacional); formato em `GruposNt009In` do OpenAPI. Recusados na rota municipal. */
  ajuste_bc?: Record<string, unknown>;
  atividade_evento?: Record<string, unknown>;
  imovel?: Record<string, unknown>;
  bens_moveis?: { ncm: string; descricao: string; quantidade: number }[];
  condominios?: Record<string, unknown>;
}

/**
 * Substituição de NFS-e (`POST /v1/emissoes/{invoice_id}/substituicao`): o serviço da substituta e o motivo.
 *
 * NFS-e nacional: `codigo_cancelamento` é o `cMotivo` da substituição ("01" a "05" ou "99") e `motivo` (15 a 255
 * caracteres) é obrigatório com "99"; a competência é a da substituída. NFS-e municipal ABRASF 2.04: "1" a "5".
 */
export interface SubstituicaoNfse {
  valor: number;
  descricao: string;
  competencia?: string;
  tomador_documento?: string;
  tomador_nome?: string;
  tomador_email?: string;
  referencia_externa?: string;
  codigo_cancelamento: "01" | "02" | "03" | "04" | "05" | "99" | "1" | "2" | "3" | "4" | "5";
  motivo?: string;
}

/** Um serviço do lote de RPS (`POST /v1/nfse/lotes-rps`): os campos de negócio de `Emissao`. */
export interface ItemLoteRps {
  valor: number;
  descricao: string;
  competencia?: string;
  tomador_documento?: string;
  tomador_nome?: string;
  tomador_email?: string;
  referencia_externa?: string;
}

export interface LoteRps {
  itens: ItemLoteRps[];
  ambiente?: "homologacao" | "producao";
  municipio_ibge?: string;
  /** `RecepcionarLoteRpsSincrono`: as notas voltam na própria chamada. */
  sincrono?: boolean;
}

/** Lote de RPS da NFS-e municipal ABRASF 2.04: `enviado` espera `consultarLoteRps` até sair da fila. */
export interface LoteRpsSituacao {
  id: string;
  status: "enviando" | "enviado" | "processado" | "rejeitado" | "ambiguo";
  municipio_ibge: string;
  ambiente: "homologacao" | "producao";
  numero_lote: number;
  protocolo: string | null;
  situacao_municipio: "1" | "2" | "3" | "4" | null;
  mensagem: string | null;
  itens: {
    invoice_id: string;
    rps_numero: number;
    rps_serie: string;
    status: string;
    chave: string | null;
    erro: string | null;
  }[];
  ja_existia: boolean;
}

export interface ConsultaNfseMunicipal {
  pagina: number | null;
  notas: {
    numero: string;
    codigo_verificacao: string;
    data_emissao: string;
    cancelada: boolean;
    prestador: string | null;
    rps_numero: number | null;
    rps_serie: string | null;
  }[];
  mensagens: { codigo: string; mensagem: string; correcao: string | null }[];
}

export interface Cancelamento {
  c_motivo: string;
  x_motivo: string;
}

export interface Procedencia {
  fonte: string;
  sha256_origem: string;
  extraido_em: string;
  aviso?: string | null;
}

export interface ItemNcm {
  codigo: string;
  descricao: string;
  inicio: string;
  fim: string;
  vigente: boolean;
}

export interface ListaNcm {
  total: number;
  tamanho_tabela: number;
  itens: ItemNcm[];
  procedencia: Procedencia;
}

export interface ItemNbs {
  codigo: string;
  descricao: string;
  formato_origem: string;
  nivel: number;
}

export interface ListaNbs {
  total: number;
  tamanho_tabela: number;
  itens: ItemNbs[];
  procedencia: Procedencia;
}

export interface ItemCest {
  cest: string;
  item: string;
  descricao: string;
  ncms: string[];
  ncm_texto: string;
  ncm_parcial: boolean;
  revogado: boolean;
  contexto: string;
}

export interface ListaCest {
  total: number;
  tamanho_tabela: number;
  itens: ItemCest[];
  procedencia: Procedencia;
}

export interface ItemPedidoNfe {
  codigo?: string;
  descricao: string;
  ncm: string;
  cfop: string;
  unidade: string;
  quantidade: number | string;
  valor_unitario: number | string;
  desconto?: number | string;
  cst?: string;
  aliquota_icms?: number | string;
  valor_icms?: number | string;
}

export interface Endereco {
  logradouro: string;
  numero: string;
  bairro: string;
  municipio: string;
  codigo_municipio: string;
  uf: string;
  cep: string;
}

export interface PedidoNfe {
  /** Exatamente um entre `cnpj` (letras aceitas) e `cpf` (produtor rural, série 920 a 969). */
  emitente: Endereco & { nome: string; ie: string; crt: string; telefone?: string } & (
      | { cnpj: string; cpf?: never }
      | { cpf: string; cnpj?: never }
    );
  destinatario: Endereco & { documento: string; nome: string };
  itens: ItemPedidoNfe[];
  /** Série da nota (padrão 1). Emitente `cpf`: 920 a 969, cadastrada em `/v1/me/produtores-rurais`. */
  serie?: number;
  natureza_operacao?: string;
  modelo?: "55";
  ambiente?: "1" | "2";
  modalidade_frete?: string;
  informacoes_adicionais?: string;
  incluir_ibscbs?: boolean;
  validar_ncm?: boolean;
  /** 1 normal; 4 EPEC; 6 SVC-AN; 7 SVC-RS (a SVC tem de ser a da UF do emitente). */
  tipo_emissao?: "1" | "4" | "6" | "7";
  /** Obrigatório fora da emissão normal: `dhCont` e `xJust` (15 a 256). */
  contingencia?: { dh_cont: string; justificativa: string };
}

export interface NfeGerada {
  chave: string;
  xml: string;
  assinado: boolean;
  transmitido: false;
}

/** Estados da intenção local de cancelamento de NFC-e. Nenhum equivale a evento aceito pela SEFAZ. */
export type StatusCancelamentoNfce = "pending" | "simulated_accepted" | "simulated_rejected";

/** `POST|GET /v1/nfce/{chave}/cancelamento` — evento 110111 transmitido; `registrado`/`autorizada` só com a prova. */
export interface CancelamentoNfce {
  chave: string;
  justificativa: string;
  status: StatusCancelamentoNfce;
  cstat?: string;
  motivo?: string | null;
  simulada: boolean;
  aceito_sinteticamente?: boolean;
  autorizada?: boolean;
  protocolo?: string | null;
  evento_preparado?: boolean;
  evento_preparado_em?: string | null;
  tipo_evento?: string | null;
  sequencia?: number | null;
  registrado?: boolean;
  ja_estava_registrado?: boolean;
  cancelamento_a_confirmar?: boolean;
}

/** Estados da regularização de NFC-e off-line (`authorized` só com a prova gravada; os sintéticos só em /simular). */
export type StatusRegularizacaoNfce =
  | "pending"
  | "processing"
  | "simulated"
  | "not_found"
  | "rejected"
  | "error"
  | "authorized";

/** `POST|GET /v1/nfce/{chave}/regularizacao` — `autorizada` e `protocolo` só com a prova gravada. */
export interface RegularizacaoNfce {
  chave: string;
  status: StatusRegularizacaoNfce;
  cstat?: string;
  motivo?: string | null;
  tentativas: number;
  simulada: boolean;
  autorizada?: boolean;
  protocolo?: string | null;
}

/** `PedidoNfceIn`: o pedido de NF-e mais os campos que só a NFC-e exige. */
export interface PedidoNfce extends Omit<PedidoNfe, "tipo_emissao"> {
  /** URL pública que compõe o QR Code da UF. */
  url_qrcode: string;
  /** URL pública de consulta pela chave. */
  url_consulta: string;
  /** `9` = contingência off-line; exige `assinatura_qrcode` e `contingencia` (dhCont/xJust). */
  tipo_emissao?: "1" | "9";
  assinatura_qrcode?: string | null;
}

/** `DocumentoEmitidoOut` — desfecho de CT-e/MDF-e. */
export interface DocumentoTransporte {
  chave: string;
  cstat: string;
  motivo?: string | null;
  protocolo?: string | null;
  autorizado: boolean;
  /** Presente quando o documento foi emitido em contingência (MDF-e tpEmis 2). */
  contingencia?: Contingencia | null;
  em_processamento?: boolean;
}

/** `EventoOut`/`EventoMDFeOut` — desfecho de evento de CT-e ou de MDF-e. */
export interface EventoTransporte {
  chave: string;
  tipo_evento: string;
  sequencia: number;
  cstat: string;
  motivo?: string | null;
  protocolo?: string | null;
  aceito: boolean;
  duplicado?: boolean;
  /**
   * MDF-e, CT-e e CT-e OS: há protocolo e `procEventoMDFe`/`procEventoCTe` gravados. Aceite por 631 vem
   * com `false`.
   */
  comprovado?: boolean;
}

/** Evento de marcação do Fisco (240140, 240160 a 240162, 240170; 240150/240151 só na NFCom). */
export interface EventoFisco {
  tipo_evento: string;
  descricao: string;
  sequencia: number;
  cstat?: string | null;
  protocolo?: string | null;
}

/** `StatusNFComOut` — status do serviço da NFCom: 107 em operação, 108/109 paralisado. */
export interface StatusNFComOut {
  uf: string;
  ambiente: string;
  cstat: string;
  motivo?: string | null;
  em_operacao: boolean;
  recebido_em?: string | null;
  tempo_medio_s?: string | null;
  retorno_previsto?: string | null;
  observacao?: string | null;
}

/** `NFComOut` — NFCom gravada (`/v1/nfcom`): `autorizado` só com protocolo de 16 dígitos e `nfcomProc`; `cstat` é
 * sempre o do autorizador. */
export interface NFComOut {
  chave: string;
  numero: number;
  serie: number;
  ambiente: string;
  cstat?: string | null;
  motivo?: string | null;
  protocolo?: string | null;
  autorizado: boolean;
  cancelado: boolean;
  /** A consulta deu o documento por cancelado (cStat 101) sem o procEvento que prova: nem autorizado nem cancelado. */
  situacao_incerta?: boolean;
  /** O Fisco registrou 240140 (documento de substituição autorizado). */
  substituida?: boolean;
  /** Eventos de marcação do Fisco (§3.6.2 dos MOC) gravados com prova pela consulta. */
  eventos_fisco?: EventoFisco[];
  /** Envio sem desfecho comprovado (sem resposta, ou autorização sem protocolo válido): `cstat` vem nulo. */
  sem_confirmacao?: boolean;
  /** Emitida off-line (`tipo_emissao` 2, MOC NFCom §11): prazo e situação da transmissão posterior. */
  /** Com `sem_confirmacao` (sem resposta ou duplicidade, 204 e 539): a rota que consulta a chave e decide. */
  proxima_acao?: string | null;
  contingencia?: Contingencia | null;
  /** `true` na repetição da mesma `Idempotency-Key`: o documento que ela já tinha criado. */
  ja_existia?: boolean;
}

/** `NFAgOut` — NFAg gravada (`/v1/nfag`): mesmo contrato da NFCom (`autorizado` só com protocolo de 16 dígitos). */
export type NFAgOut = NFComOut;

/** `StatusNFAgOut` — status do serviço da NFAg (MOC NFAg §4.4): 107 em operação, 108/109 paralisado. */
export interface StatusNFAg {
  cstat: string;
  motivo?: string | null;
  em_operacao: boolean;
  ambiente?: string | null;
  tempo_medio?: string | null;
  retorno_previsto?: string | null;
  momento?: string | null;
}

/** `NFGasOut` — NFGás gravada (`/v1/nfgas`): mesmo contrato da NFCom (`autorizado` só com protocolo de 16 dígitos). */
export type NFGasOut = NFComOut;

/** `StatusNFGas` — status do serviço da NFGás (MOC NFGas §4.4): o mesmo da NFAg. */
export type StatusNFGas = StatusNFAg;

/** `pgto` da vinculação de pagamento (NT 2026.001 v1.01 §3; `TPagamentoRTC`). */
export interface PagamentoVinculado {
  nPag: number;
  idTransacao: string;
  tpMeioPgto: string;
  CNPJReceb: string;
  CNPJBasePSP: string;
}

/** `EventoDCeOut` — cancelamento da DC-e (110111, o único evento dela). */
export interface EventoDCe {
  chave: string;
  tipo_evento: string;
  sequencia: number;
  cstat: string | null;
  motivo: string | null;
  protocolo: string | null;
  /** `true` só com o `procEventoDCe` gravado: a duplicidade (573) sem prova não é aceite. */
  aceito: boolean;
  duplicado: boolean;
  comprovado: boolean;
  proxima_acao?: string | null;
}

/** `StatusDCeOut` — serviço do Ambiente Nacional da DCe (`GET /v1/dce/status`). */
export interface StatusDCe {
  autorizador: string;
  ambiente: string;
  cstat: string;
  motivo: string | null;
  em_operacao: boolean;
  tempo_medio_s: number | null;
  observacao: string | null;
}

/** `DCeOut` — DC-e gravada (`/v1/dce`): `autorizado` só com protocolo de 16 dígitos e `dceProc`; `cstat` é sempre
 * o do autorizador. A DC-e é a declaração de conteúdo de quem NÃO é contribuinte do ICMS (não é documento de venda). */
export interface DCeOut {
  chave: string;
  numero: number;
  serie: number;
  ambiente: string;
  /** 1 normal, 2 contingência off-line (transmissão posterior por `/v1/contingencia/{chave}/transmitir`). */
  tp_emis: string;
  cstat?: string | null;
  motivo?: string | null;
  protocolo?: string | null;
  autorizado: boolean;
  cancelado: boolean;
  /**
   * Sem desfecho comprovado (inclusive SOAP Fault): consulte (`proxima_acao`) antes de reenviar. `cstat` vem nulo sem resposta válida e com o
   * código do autorizador na duplicidade (451, 452 e 453) e no 101 sem o evento de cancelamento.
   */
  sem_confirmacao?: boolean;
  proxima_acao?: string | null;
}

/** `CorrecaoIn` — uma linha da carta de correção de transporte. */
export interface CorrecaoTransporte {
  grupo: string;
  campo: string;
  valor: string;
  item?: number | null;
}

/** `EventoGravadoOut` — evento de CT-e OS gravado, com o desfecho. */
export interface EventoGravado {
  tipo_evento: string;
  sequencia: number;
  situacao: "registrado" | "duplicado" | "recusado" | "pendente";
  cstat?: string | null;
  motivo?: string | null;
  protocolo?: string | null;
  comprovado: boolean;
}

/** `CTeOSGravadoOut` — CT-e OS gravado neste tenant. */
export interface CteOsGravado {
  chave: string;
  numero?: string | null;
  serie?: string | null;
  ambiente: string;
  situacao: "gerado" | "sem_confirmacao" | "autorizado" | "nao_autorizado" | "cancelado";
  cstat?: string | null;
  motivo?: string | null;
  protocolo?: string | null;
  autorizado: boolean;
  cancelado_em?: string | null;
  eventos: EventoGravado[];
}

export interface EventoNf3e {
  tipo_evento: string;
  sequencia: number;
  cstat?: string | null;
  motivo?: string | null;
  protocolo?: string | null;
  /** 135/134/136 com protocolo e `procEventoNF3e` validado no XSD. */
  registrado: boolean;
}

/** `NF3eOut` — NF3e (modelo 66) gravada neste tenant (`/v1/nf3e`). */
export interface Nf3e {
  chave: string;
  numero?: string | null;
  serie?: string | null;
  ambiente: string;
  /** `contingencia`: emitida off-line (`tipo_emissao` 2), pendente de `POST /v1/contingencia/{chave}/transmitir`. */
  situacao: "sem_confirmacao" | "autorizado" | "nao_autorizado" | "cancelado" | "contingencia";
  /** `cStat` da autoridade; nunca um rótulo interno. */
  cstat?: string | null;
  motivo?: string | null;
  protocolo?: string | null;
  autorizado: boolean;
  cancelado_em?: string | null;
  eventos: EventoNf3e[];
  /** Como resolver: presente em `sem_confirmacao` e no número que é de outra nota (539). */
  proxima_acao?: string | null;
  contingencia?: Contingencia | null;
}

export interface Opcoes {
  baseUrl?: string;
  apiKey?: string;
  /** Injetável para teste; padrão `globalThis.fetch`. */
  fetch?: typeof fetch;
}

export class ClienteNotas {
  private readonly baseUrl: string;
  private readonly apiKey: string;
  private readonly http: typeof fetch;

  constructor(opcoes: Opcoes) {
    this.baseUrl = (opcoes.baseUrl ?? "http://localhost:8081").replace(/\/+$/, "");
    this.apiKey = opcoes.apiKey ?? "";
    this.http = opcoes.fetch ?? globalThis.fetch;
  }

  private cabecalhos(): Record<string, string> {
    return this.apiKey ? { "X-API-Key": this.apiKey } : {};
  }

  private async pedir<T>(caminho: string, init: RequestInit = {}): Promise<T> {
    const resposta = await this.http(`${this.baseUrl}${caminho}`, {
      ...init,
      headers: { ...this.cabecalhos(), ...(init.headers as Record<string, string> | undefined) },
    });

    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    if (resposta.status === 204) {
      return undefined as T;
    }
    return (await resposta.json()) as T;
  }

  /** `POST /v1/tenants` */
  criarTenant(dados: {
    slug: string;
    nome: string;
    email_contato?: string;
    webhook_url?: string;
  }): Promise<TenantCriado> {
    return this.pedir<TenantCriado>("/v1/tenants", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(dados),
    });
  }

  /** `GET /v1/me/config-fiscal` */
  obterConfigFiscal(): Promise<ConfigFiscal> {
    return this.pedir<ConfigFiscal>("/v1/me/config-fiscal");
  }

  /** `PUT /v1/me/config-fiscal` */
  salvarConfigFiscal(config: ConfigFiscal): Promise<ConfigFiscal> {
    return this.pedir<ConfigFiscal>("/v1/me/config-fiscal", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(config),
    });
  }

  /**
   * `PUT /v1/me/aliquotas-ibscbs/{ano}` — idempotente. Ano com referência oficial devolve 409
   * `ALIQUOTA_REFERENCIA_OFICIAL_VIGENTE`. Apuração já consolidada só muda ao reconsolidar.
   */
  definirAliquotaIbsCbs(ano: number, dados: AliquotaIbsCbsIn): Promise<AliquotaIbsCbs> {
    return this.pedir<AliquotaIbsCbs>(`/v1/me/aliquotas-ibscbs/${encodeURIComponent(ano)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(dados),
    });
  }

  /** `GET /v1/me/aliquotas-ibscbs/{ano}` — 404 `ALIQUOTA_INFORMADA_NAO_ENCONTRADA` sem registro. */
  aliquotaIbsCbs(ano: number): Promise<AliquotaIbsCbs> {
    return this.pedir<AliquotaIbsCbs>(`/v1/me/aliquotas-ibscbs/${encodeURIComponent(ano)}`);
  }

  /** `DELETE /v1/me/aliquotas-ibscbs/{ano}` */
  removerAliquotaIbsCbs(ano: number): Promise<void> {
    return this.pedir<void>(`/v1/me/aliquotas-ibscbs/${encodeURIComponent(ano)}`, {
      method: "DELETE",
    });
  }

  /** `PUT /v1/me/integra-contador/credencial` — grava a credencial do contrato; o segredo nunca volta. */
  gravarCredencialIntegra(dados: {
    contratante_cnpj: string;
    consumer_key: string;
    consumer_secret: string;
  }): Promise<CredencialIntegra> {
    return this.pedir<CredencialIntegra>("/v1/me/integra-contador/credencial", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(dados),
    });
  }

  /** `GET /v1/me/integra-contador/credencial` */
  credencialIntegra(): Promise<CredencialIntegra> {
    return this.pedir<CredencialIntegra>("/v1/me/integra-contador/credencial");
  }

  /** `DELETE /v1/me/integra-contador/credencial` */
  apagarCredencialIntegra(): Promise<void> {
    return this.pedir<void>("/v1/me/integra-contador/credencial", { method: "DELETE" });
  }

  /** `GET /v1/integra-contador/pgdasd/declaracoes` — índice por ano-calendário **ou** período. */
  declaracoesPgdasd(
    ambiente: AmbienteIntegra,
    contribuinte: string,
    filtro: { ano_calendario: string } | { periodo_apuracao: string },
  ): Promise<ConsultaIntegra> {
    const query = new URLSearchParams({ ambiente, contribuinte, ...filtro });
    return this.pedir<ConsultaIntegra>(`/v1/integra-contador/pgdasd/declaracoes?${query}`);
  }

  /** `GET /v1/integra-contador/pgdasd/declaracoes/ultima` */
  ultimaDeclaracaoPgdasd(
    ambiente: AmbienteIntegra,
    contribuinte: string,
    periodo_apuracao: string,
  ): Promise<ConsultaIntegra> {
    const query = new URLSearchParams({ ambiente, contribuinte, periodo_apuracao });
    return this.pedir<ConsultaIntegra>(`/v1/integra-contador/pgdasd/declaracoes/ultima?${query}`);
  }

  /** `GET /v1/integra-contador/pgdasd/declaracoes/{numero_declaracao}` */
  declaracaoPgdasd(
    ambiente: AmbienteIntegra,
    contribuinte: string,
    numero_declaracao: string,
  ): Promise<ConsultaIntegra> {
    const query = new URLSearchParams({ ambiente, contribuinte });
    return this.pedir<ConsultaIntegra>(
      `/v1/integra-contador/pgdasd/declaracoes/${encodeURIComponent(numero_declaracao)}?${query}`,
    );
  }

  /** `GET /v1/integra-contador/pgdasd/das/{numero_das}/extrato` */
  extratoDasPgdasd(
    ambiente: AmbienteIntegra,
    contribuinte: string,
    numero_das: string,
  ): Promise<ConsultaIntegra> {
    const query = new URLSearchParams({ ambiente, contribuinte });
    return this.pedir<ConsultaIntegra>(
      `/v1/integra-contador/pgdasd/das/${encodeURIComponent(numero_das)}/extrato?${query}`,
    );
  }

  /** `POST /v1/integra-contador/pgdasd/declaracoes/calculo` — valores da Receita sem transmitir. */
  calcularDeclaracaoPgdasd(pedido: DeclaracaoPgdasd): Promise<unknown> {
    return this.pedir<unknown>("/v1/integra-contador/pgdasd/declaracoes/calculo", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/integra-contador/pgdasd/declaracoes` — ato oficial perante a Receita. Repetir a mesma
   * `idempotencyKey` nunca transmite de novo; 504 `INTEGRA_CONTADOR_RESULTADO_INDETERMINADO` pede
   * `reconciliarOperacaoIntegra`, nunca outro envio.
   */
  declararPgdasd(pedido: DeclaracaoPgdasd, idempotencyKey: string): Promise<OperacaoIntegra> {
    return this.pedir<OperacaoIntegra>("/v1/integra-contador/pgdasd/declaracoes", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/integra-contador/pgdasd/das` — gera o DAS com idempotência. */
  gerarDasPgdasd(pedido: DasPgdasd, idempotencyKey: string): Promise<OperacaoIntegra> {
    return this.pedir<OperacaoIntegra>("/v1/integra-contador/pgdasd/das", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/integra-contador/operacoes/{operacao_id}` */
  operacaoIntegra(operacao_id: string): Promise<OperacaoIntegra> {
    return this.pedir<OperacaoIntegra>(
      `/v1/integra-contador/operacoes/${encodeURIComponent(operacao_id)}`,
    );
  }

  /**
   * `POST /v1/integra-contador/operacoes/{operacao_id}/reconciliar` — consulta, nunca reenvia. Sem número
   * novo no índice a operação continua aberta (`aviso`): ausência não prova que a Receita não recebeu.
   * `liberarReenvio` é a decisão explícita de quem opera e só vale para operação `indeterminada`.
   */
  reconciliarOperacaoIntegra(operacao_id: string, liberarReenvio = false): Promise<OperacaoIntegra> {
    return this.pedir<OperacaoIntegra>(
      `/v1/integra-contador/operacoes/${encodeURIComponent(operacao_id)}/reconciliar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ liberar_reenvio: liberarReenvio }),
      },
    );
  }

  /** `PUT /v1/me/integra-contador/limites` — teto e orçamento por janela; sem eles, produção não chama nada. */
  gravarLimitesIntegra(limites: LimitesIntegra): Promise<LimitesIntegra & { configurado: boolean }> {
    return this.pedir<LimitesIntegra & { configurado: boolean }>("/v1/me/integra-contador/limites", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(limites),
    });
  }

  /** `GET /v1/me/integra-contador/limites` */
  limitesIntegra(): Promise<Partial<LimitesIntegra> & { configurado: boolean }> {
    return this.pedir<Partial<LimitesIntegra> & { configurado: boolean }>(
      "/v1/me/integra-contador/limites",
    );
  }

  /** `GET /v1/integra-contador/consumo` — consulte antes de gastar. */
  consumoIntegra(): Promise<ConsumoIntegra> {
    return this.pedir<ConsumoIntegra>("/v1/integra-contador/consumo");
  }

  /**
   * `POST /v1/integra-contador/procuradores/termo` — envia o termo de autorização assinado pelo procurador
   * (XML em base64, sem alteração); o token fica selado no tenant até a meia-noite do dia seguinte.
   */
  enviarTermoProcuradorIntegra(termo: {
    ambiente: AmbienteIntegra;
    procurador: string;
    contribuinte: string;
    xml_base64: string;
  }): Promise<{ procurador: string; expira_em: string }> {
    return this.pedir<{ procurador: string; expira_em: string }>(
      "/v1/integra-contador/procuradores/termo",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(termo),
      },
    );
  }

  /** `POST /v1/integra-contador/consultas` — procurações, regime de apuração, DEFIS e demais leituras. */
  consultarIntegra(pedido: ConsultaServicoIntegra): Promise<ConsultaIntegra> {
    return this.pedir<ConsultaIntegra>("/v1/integra-contador/consultas", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/integra-contador/transmissoes` — ato oficial (DEFIS, opção de regime). Repetir a mesma
   * `idempotencyKey` nunca transmite de novo; 504 pede `reconciliarOperacaoIntegra`.
   */
  transmitirIntegra(pedido: TransmissaoIntegra, idempotencyKey: string): Promise<OperacaoIntegra> {
    return this.pedir<OperacaoIntegra>("/v1/integra-contador/transmissoes", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/integra-contador/emissoes` — DAS do MEI, CCMEI e DAS de excesso. A mesma `idempotencyKey`
   * nunca gera outro documento; 504 pede `reconciliarOperacaoIntegra`.
   */
  emitirIntegra(pedido: ConsultaServicoIntegra, idempotencyKey: string): Promise<OperacaoIntegra> {
    return this.pedir<OperacaoIntegra>("/v1/integra-contador/emissoes", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/me/certificados` */
  listarCertificados(): Promise<Certificado[]> {
    return this.pedir<Certificado[]>("/v1/me/certificados");
  }

  /** `POST /v1/me/certificados` (multipart) */
  enviarCertificado(arquivo: Blob, senha: string, apelido?: string): Promise<Certificado> {
    const corpo = new FormData();
    corpo.append("arquivo", arquivo);
    corpo.append("senha", senha);
    if (apelido) {
      corpo.append("apelido", apelido);
    }
    return this.pedir<Certificado>("/v1/me/certificados", { method: "POST", body: corpo });
  }

  /** `POST /v1/integracoes/dz23/vendas` — venda paga vira **NFS-e** (não NF-e). */
  registrarVendaPaga(venda: VendaDz23): Promise<unknown> {
    return this.pedir("/v1/integracoes/dz23/vendas", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(venda),
    });
  }

  /** `POST /v1/emissoes` */
  emitirNfse(emissao: Emissao): Promise<unknown> {
    return this.pedir("/v1/emissoes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(emissao),
    });
  }

  /** `GET /v1/emissoes` */
  listarEmissoes(): Promise<unknown[]> {
    return this.pedir<unknown[]>("/v1/emissoes");
  }

  /** `GET /v1/emissoes/{invoice_id}` */
  obterEmissao(invoiceId: string): Promise<unknown> {
    return this.pedir(`/v1/emissoes/${encodeURIComponent(invoiceId)}`);
  }

  /**
   * `POST /v1/nfse/lotes-rps` — envia o lote de RPS ao município (`RecepcionarLoteRps`, assíncrono).
   *
   * O lote é tudo-ou-nada e devolve o protocolo; repetir a **mesma** `Idempotency-Key` devolve o lote que
   * já existe, sem reenviar. Só para município de rota municipal (ABRASF 2.04).
   */
  enviarLoteRps(lote: LoteRps, idempotencyKey: string): Promise<LoteRpsSituacao> {
    return this.pedir<LoteRpsSituacao>("/v1/nfse/lotes-rps", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(lote),
    });
  }

  /** `GET /v1/nfse/lotes-rps/{lote_id}` — situação gravada, sem falar com o município. */
  obterLoteRps(loteId: string): Promise<LoteRpsSituacao> {
    return this.pedir<LoteRpsSituacao>(`/v1/nfse/lotes-rps/${encodeURIComponent(loteId)}`);
  }

  /** `POST /v1/nfse/lotes-rps/{lote_id}/consultar` — uma consulta ao município por chamada (`ConsultarLoteRps`). */
  consultarLoteRps(loteId: string): Promise<LoteRpsSituacao> {
    return this.pedir<LoteRpsSituacao>(`/v1/nfse/lotes-rps/${encodeURIComponent(loteId)}/consultar`, {
      method: "POST",
    });
  }

  /** `POST /v1/emissoes/{invoice_id}/reconciliar` — consulta a DPS da emissão em `processing` e a conclui se a nota existe. */
  reconciliarEmissao(invoiceId: string): Promise<unknown> {
    return this.pedir(`/v1/emissoes/${encodeURIComponent(invoiceId)}/reconciliar`, { method: "POST" });
  }

  /**
   * `POST /v1/emissoes/{invoice_id}/substituicao` — emite a substituta e, confirmada a troca, cancela a antiga.
   *
   * NFS-e nacional: a DPS sai com o grupo `subst` e o Sistema Nacional registra sozinho o cancelamento por
   * substituição (105102) na antiga. A substituta é uma emissão nova, idempotente por `Idempotency-Key`; resposta
   * 502 ambígua não se repete com outra chave: reconcilie a substituta em `reconciliarEmissao`.
   *
   * NFS-e municipal ABRASF 2.04: `SubstituirNfse` no município (`codigo_cancelamento` "1" a "5"); a antiga só é
   * cancelada quando o município confirma.
   */
  substituirEmissao(
    invoiceId: string,
    substituicao: SubstituicaoNfse,
    idempotencyKey: string,
  ): Promise<unknown> {
    return this.pedir(`/v1/emissoes/${encodeURIComponent(invoiceId)}/substituicao`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(substituicao),
    });
  }

  /** `GET /v1/nfse/municipal/{prestadas|tomadas|faixa}` — leitura; `ambiente` é obrigatório nos filtros. */
  consultarNfseMunicipal(
    tipo: "prestadas" | "tomadas" | "faixa",
    filtros: Record<string, string | number>,
  ): Promise<ConsultaNfseMunicipal> {
    const parametros = new URLSearchParams(
      Object.entries(filtros).map(([chave, valor]) => [chave, String(valor)]),
    );
    return this.pedir<ConsultaNfseMunicipal>(`/v1/nfse/municipal/${tipo}?${parametros.toString()}`);
  }

  /** `POST /v1/emissoes/{invoice_id}/cancelamento` (NFS-e nacional) */
  cancelarEmissao(invoiceId: string, cancelamento: Cancelamento): Promise<unknown> {
    return this.pedir(`/v1/emissoes/${encodeURIComponent(invoiceId)}/cancelamento`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(cancelamento),
    });
  }

  /** `GET /v1/emissoes/{invoice_id}/representacao` — PDF (DANFSe). */
  async representacaoPdf(invoiceId: string): Promise<ArrayBuffer> {
    const resposta = await this.http(
      `${this.baseUrl}/v1/emissoes/${encodeURIComponent(invoiceId)}/representacao`,
      { headers: this.cabecalhos() },
    );
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.arrayBuffer();
  }

  /** `GET /v1/tabelas/ncm?q=` — busca por código ou descrição (sem acento). */
  buscarNcm(termo: string, limite = 20): Promise<ListaNcm> {
    const consulta = new URLSearchParams({ q: termo, limite: String(limite) });
    return this.pedir<ListaNcm>(`/v1/tabelas/ncm?${consulta.toString()}`);
  }

  /** `GET /v1/tabelas/ncm/{codigo}` — consulta com vigência opcional. */
  consultarNcm(codigo: string, quando?: string): Promise<ItemNcm> {
    const consulta = quando ? `?quando=${encodeURIComponent(quando)}` : "";
    return this.pedir<ItemNcm>(`/v1/tabelas/ncm/${encodeURIComponent(codigo)}${consulta}`);
  }

  /** `GET /v1/tabelas/nbs?q=` */
  buscarNbs(termo: string, limite = 20): Promise<ListaNbs> {
    const consulta = new URLSearchParams({ q: termo, limite: String(limite) });
    return this.pedir<ListaNbs>(`/v1/tabelas/nbs?${consulta.toString()}`);
  }

  /** `GET /v1/tabelas/nbs/{codigo}` */
  consultarNbs(codigo: string): Promise<ItemNbs> {
    return this.pedir<ItemNbs>(`/v1/tabelas/nbs/${encodeURIComponent(codigo)}`);
  }

  /** `GET /v1/tabelas/cest?q=` — só CEST vigente. */
  buscarCest(termo: string, limite = 20): Promise<ListaCest> {
    const consulta = new URLSearchParams({ q: termo, limite: String(limite) });
    return this.pedir<ListaCest>(`/v1/tabelas/cest?${consulta.toString()}`);
  }

  /** `GET /v1/tabelas/cest/{codigo}` — inclui revogado, com a flag. */
  consultarCest(codigo: string): Promise<ItemCest[]> {
    return this.pedir<ItemCest[]>(`/v1/tabelas/cest/${encodeURIComponent(codigo)}`);
  }

  /**
   * `POST /v1/nfe/gerar` — monta e assina a NF-e e devolve o XML, **sem transmitir** (`transmitido: false`).
   *
   * Para transmitir use `emitirNfe`. Esta rota existe para quem quer o XML na mão (conferência, arquivo).
   */
  gerarNfe(pedido: PedidoNfe): Promise<NfeGerada> {
    return this.pedir<NfeGerada>("/v1/nfe/gerar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }
  /** `GET /v1/nfe/documentos` — notas do tenant, mais recentes primeiro (cursor, não offset). */
  listarDocumentos(opcoes: {
    limite?: number;
    cursor?: string;
    apenasAutorizados?: boolean;
  } = {}): Promise<ListaDocumentos> {
    const parametros = new URLSearchParams({ limite: String(opcoes.limite ?? 20) });
    if (opcoes.cursor) parametros.set("cursor", opcoes.cursor);
    if (opcoes.apenasAutorizados) parametros.set("apenas_autorizados", "true");
    return this.pedir<ListaDocumentos>(`/v1/nfe/documentos?${parametros.toString()}`);
  }

  /**
   * `POST /v1/nfe/emitir` — transmite de verdade.
   *
   * Exige chave com escopo explícito e `Idempotency-Key`. Repetir a **mesma** chave com o **mesmo pedido** devolve o
   * mesmo documento (`ja_existia: true`), então o retry do lado do cliente é seguro apenas com a chave repetida.
   * A mesma chave com outro pedido, ou usada por outro tipo de documento, é 409 `IDEMPOTENCIA_CONFLITO` (nada é
   * emitido): uma venda nova precisa de chave nova.
   */
  emitirNfe(pedido: PedidoNfe, idempotencyKey: string): Promise<NfeEmitida> {
    return this.pedir<NfeEmitida>("/v1/nfe/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/nfe/status` — situação do serviço de autorização. `cStat 107` **não** é autorização. */
  statusNfe(uf: string, ambiente: "1" | "2" = "2"): Promise<NfeStatus> {
    return this.pedir<NfeStatus>(`/v1/nfe/status?uf=${encodeURIComponent(uf)}&ambiente=${ambiente}`);
  }

  /** `GET /v1/nfe/{chave}/situacao` — o que a SEFAZ responde sobre a chave (não altera nada). */
  consultarSituacaoNfe(chave: string, uf: string): Promise<NfeSituacao> {
    return this.pedir<NfeSituacao>(
      `/v1/nfe/${encodeURIComponent(chave)}/situacao?uf=${encodeURIComponent(uf)}`,
    );
  }

  /**
   * `POST /v1/nfe/{chave}/reconciliar` — resolve documento em `SEM_CONF`.
   *
   * Use **depois** de um `AUTORIZADOR_INACESSIVEL`: consulta a chave e aplica o veredito, evitando
   * reenvio às cegas (que duplicaria).
   */
  reconciliarNfe(chave: string, uf: string): Promise<NfeReconciliacao> {
    return this.pedir<NfeReconciliacao>(
      `/v1/nfe/${encodeURIComponent(chave)}/reconciliar?uf=${encodeURIComponent(uf)}`,
      { method: "POST" },
    );
  }

  /**
   * `POST /v1/nfe/recibos/{recibo}` — desfecho do lote assíncrono (`105`).
   * `modelo` "65" consulta o recibo da NFC-e emitida com `sincrono=false`.
   */
  consultarReciboNfe(recibo: string, uf: string, modelo: "55" | "65" = "55"): Promise<NfeRecibo> {
    const sufixo = modelo === "55" ? "" : `&modelo=${modelo}`;
    return this.pedir<NfeRecibo>(
      `/v1/nfe/recibos/${encodeURIComponent(recibo)}?uf=${encodeURIComponent(uf)}${sufixo}`,
      { method: "POST" },
    );
  }

  /**
   * `POST /v1/nfe/{chave}/cancelar` — evento 110111. `cStat 573` volta como `ja_estava_registrado`; a nota só está
   * cancelada com `cancelamento_a_confirmar` falso (a consulta trouxe a prova do evento).
   */
  cancelarNfe(chave: string, justificativa: string): Promise<NfeEvento> {
    return this.pedir<NfeEvento>(`/v1/nfe/${encodeURIComponent(chave)}/cancelar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ justificativa }),
    });
  }

  /** `POST /v1/nfe/{chave}/carta-correcao` — evento 110110. */
  cartaCorrecaoNfe(chave: string, correcao: string): Promise<NfeEvento> {
    return this.pedir<NfeEvento>(`/v1/nfe/${encodeURIComponent(chave)}/carta-correcao`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ correcao }),
    });
  }

  // ------------------------------------------------------------------ NFC-e

  /**
   * `POST /v1/nfce/gerar` — monta e assina a NFC-e e devolve o XML, **sem transmitir**.
   *
   * Para transmitir use `emitirNfce`. A NFC-e exige `url_qrcode` e `url_consulta` públicas.
   */
  gerarNfce(pedido: PedidoNfce): Promise<NfeGerada> {
    return this.pedir<NfeGerada>("/v1/nfce/gerar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/nfce/emitir` — transmite a NFC-e de verdade.
   *
   * Exige chave com escopo de transmissão e `Idempotency-Key`. Em contingência offline
   * (`tipo_emissao: "9"`) o pedido precisa de `assinatura_qrcode`.
   */
  emitirNfce(pedido: PedidoNfce, idempotencyKey: string): Promise<NfeEmitida> {
    return this.pedir<NfeEmitida>("/v1/nfce/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/nfce/{chave}/situacao?uf=` — o que a SEFAZ responde (não altera nada). */
  consultarSituacaoNfce(chave: string, uf: string): Promise<NfeSituacao> {
    return this.pedir<NfeSituacao>(
      `/v1/nfce/${encodeURIComponent(chave)}/situacao?uf=${encodeURIComponent(uf)}`,
    );
  }

  /** `POST /v1/nfce/{chave}/reconciliar?uf=` — resolve documento sem confirmação. */
  reconciliarNfce(chave: string, uf: string): Promise<NfeReconciliacao> {
    return this.pedir<NfeReconciliacao>(
      `/v1/nfce/${encodeURIComponent(chave)}/reconciliar?uf=${encodeURIComponent(uf)}`,
      { method: "POST" },
    );
  }

  /**
   * `POST /v1/nfce/{chave}/cancelamento` — transmite o evento 110111 (desde 15/12/2026; o nome ficou).
   *
   * `registrado` e `autorizada` só com a prova gravada; 573 sem ela volta com `cancelamento_a_confirmar`.
   */
  enfileirarCancelamentoNfce(chave: string, justificativa: string): Promise<CancelamentoNfce> {
    return this.pedir<CancelamentoNfce>(
      `/v1/nfce/${encodeURIComponent(chave)}/cancelamento`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ justificativa }),
      },
    );
  }

  /**
   * `POST /v1/nfce/{chave}/cancelamento-substituicao` — cancela a NFC-e por substituição (evento 110112),
   * **transmitido**. `chaveSubstituta` é a NFC-e emitida em contingência off-line para a mesma operação, já
   * autorizada (NT 2018.004). Repetir devolve o evento já registrado, sem novo envio.
   */
  cancelarNfcePorSubstituicao(
    chave: string,
    justificativa: string,
    chaveSubstituta: string,
  ): Promise<NfceCancelamentoSubstituicao> {
    return this.pedir<NfceCancelamentoSubstituicao>(
      `/v1/nfce/${encodeURIComponent(chave)}/cancelamento-substituicao`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ justificativa, chave_substituta: chaveSubstituta }),
      },
    );
  }

  /** `GET /v1/nfce/epec/servicos` — endereços do EPEC da NFC-e (SP) e o que falta para usá-los. */
  servicosEpecNfce(): Promise<ServicoEpecNfce[]> {
    return this.pedir<ServicoEpecNfce[]>("/v1/nfce/epec/servicos");
  }

  /** Prepara e assina localmente o evento 110111. Não transmite e não autoriza. */
  prepararCancelamentoNfce(chave: string): Promise<CancelamentoNfce> {
    return this.pedir<CancelamentoNfce>(
      `/v1/nfce/${encodeURIComponent(chave)}/cancelamento/preparar`,
      { method: "POST" },
    );
  }

  /** `GET /v1/nfce/{chave}/cancelamento` — o pedido e a situação real do evento 110111. */
  consultarCancelamentoNfce(chave: string): Promise<CancelamentoNfce> {
    return this.pedir<CancelamentoNfce>(
      `/v1/nfce/${encodeURIComponent(chave)}/cancelamento`,
    );
  }

  /**
   * `POST /v1/nfce/{chave}/cancelamento/simular` — grava retorno **sintético**.
   *
   * Nunca marca o documento como cancelado e nunca prova cancelamento fiscal.
   */
  simularCancelamentoNfce(
    chave: string,
    cstat: string,
    motivo?: string,
  ): Promise<CancelamentoNfce> {
    return this.pedir<CancelamentoNfce>(
      `/v1/nfce/${encodeURIComponent(chave)}/cancelamento/simular`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cstat, motivo }),
      },
    );
  }

  /** `POST /v1/nfce/{chave}/regularizacao?uf=` — regulariza agora, pelo caminho do worker (transmite). */
  regularizarNfce(chave: string, uf: string): Promise<RegularizacaoNfce> {
    return this.pedir<RegularizacaoNfce>(
      `/v1/nfce/${encodeURIComponent(chave)}/regularizacao?uf=${encodeURIComponent(uf)}`,
      { method: "POST" },
    );
  }

  /** `GET /v1/nfce/{chave}/regularizacao` — estado da regularização (a linha que o worker atualiza). */
  consultarRegularizacaoNfce(chave: string): Promise<RegularizacaoNfce> {
    return this.pedir<RegularizacaoNfce>(
      `/v1/nfce/${encodeURIComponent(chave)}/regularizacao`,
    );
  }

  /** `POST /v1/nfce/${chave}/recibo` — vincula o `nRec` persistido à NFC-e, sem transmissão. */
  enfileirarReciboNfce(chave: string, recibo: string): Promise<Record<string, unknown>> {
    return this.pedir<Record<string, unknown>>(
      `/v1/nfce/${encodeURIComponent(chave)}/recibo`,
      { method: "POST", body: JSON.stringify({ recibo }) },
    );
  }

  /** `GET /v1/nfce/${chave}/recibo` — estado local da consulta de recibo. */
  consultarReciboNfce(chave: string): Promise<Record<string, unknown>> {
    return this.pedir<Record<string, unknown>>(
      `/v1/nfce/${encodeURIComponent(chave)}/recibo`,
    );
  }

  /** `POST /v1/nfce/${chave}/recibo/simular` — retorno sintético, sem autorização fiscal. */
  simularReciboNfce(
    chave: string,
    cstat: string,
    motivo?: string,
  ): Promise<Record<string, unknown>> {
    return this.pedir<Record<string, unknown>>(
      `/v1/nfce/${encodeURIComponent(chave)}/recibo/simular`,
      { method: "POST", body: JSON.stringify({ cstat, motivo }) },
    );
  }

  /** `POST /v1/nfce/{chave}/regularizacao/simular` — retorno sintético, sem transmissão. */
  simularRegularizacaoNfce(
    chave: string,
    cstat: string,
    motivo?: string,
  ): Promise<RegularizacaoNfce> {
    return this.pedir<RegularizacaoNfce>(
      `/v1/nfce/${encodeURIComponent(chave)}/regularizacao/simular`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cstat, motivo }),
      },
    );
  }

  // ------------------------------------------------------------ transportes

  /**
   * `POST /v1/transportes/cte/emitir` — transmite o CT-e.
   *
   * O corpo é o `CTeTransmissaoIn` do OpenAPI (CT-e + `numero`, `chave`, `ambiente`; em contingência,
   * `tipo_emissao` 2 off-line com `contingencia` (dhCont/xJust) ou 7/8 na SVC da UF; o CT-e OS também). Mantido como
   * objeto para não duplicar aqui um leiaute de dezenas de campos que muda com o schema.
   *
   * `idempotencyKey` (opcional): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo envio nem novo
   * número; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`.
   */
  emitirCte(
    pedido: Record<string, unknown>,
    idempotencyKey?: string,
  ): Promise<DocumentoTransporte> {
    return this.pedir<DocumentoTransporte>("/v1/transportes/cte/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}) },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/transportes/mdfe/emitir` — transmite o MDF-e (`MDFeTransmissaoIn`).
   *
   * Mudança não aditiva: o corpo exige `modal_rodoviario` (veículo de tração com placa, tara, tipo de rodado e
   * de carroceria e de 1 a 10 condutores; opcionais `antt`, `reboques`, `codigo_agendamento_porto`, `lacres`).
   * Mudança não aditiva: o corpo exige `tipo_emitente` ("1" prestador com `descargas[].chaves_cte`, "2" carga
   * própria com `chaves_nfe`, "3" CT-e globalizado com `chaves_nfe`); opcionais `tipo_transportador`,
   * `ufs_percurso`, `seguros` e `produto_predominante`, exigidos pelo MOC conforme o tipo.
   * MDF-e fora do leiaute volta 422 `REGRA_LEIAUTE`, sem transmitir; SOAP Fault do autorizador é 502
   * `AUTORIZADOR_RECUSOU` (não retentável).
   *
   * `idempotencyKey` (opcional): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo envio nem novo
   * número; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`.
   */
  emitirMdfe(
    pedido: Record<string, unknown>,
    idempotencyKey?: string,
  ): Promise<DocumentoTransporte> {
    return this.pedir<DocumentoTransporte>("/v1/transportes/mdfe/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}) },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/transportes/cte-simplificado/emitir` — transmite o CT-e Simplificado (modelo 57, tpCTe 5 ou 6).
   *
   * O corpo é o `CTeSimplificadoTransmissaoIn` do OpenAPI. Depois de emitido é um CT-e: consulta, eventos e DACTE
   * são os do CT-e.
   *
   * `idempotencyKey` é obrigatória (rota nova): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo
   * envio nem novo número; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`.
   */
  emitirCteSimplificado(
    pedido: Record<string, unknown>,
    idempotencyKey: string,
  ): Promise<DocumentoTransporte> {
    return this.pedir<DocumentoTransporte>("/v1/transportes/cte-simplificado/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", ...{ "Idempotency-Key": idempotencyKey } },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/transportes/cte-simplificado` — XML do CT-e Simplificado (`CTeSimp`) assinado, sem transmitir.
   *
   * O corpo é o `CTeSimplificadoIn` do OpenAPI.
   *
   * `idempotencyKey` é obrigatória (rota nova): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo
   * envio nem novo número; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`.
   */
  async gerarCteSimplificado(pedido: Record<string, unknown>, idempotencyKey: string): Promise<string> {
    const resposta = await this.http(`${this.baseUrl}/v1/transportes/cte-simplificado`, {
      method: "POST",
      headers: {
        ...this.cabecalhos(),
        "Content-Type": "application/json",
        "Idempotency-Key": idempotencyKey,
      },
      body: JSON.stringify(pedido),
    });
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.text();
  }

  /**
   * `POST /v1/transportes/cte-os/emitir` — transmite o CT-e OS (modelo 67).
   *
   * O corpo é o `CTeOSTransmissaoIn` do OpenAPI.
   *
   * `idempotencyKey` (opcional): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo envio nem novo
   * número; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`.
   */
  emitirCteOs(
    pedido: Record<string, unknown>,
    idempotencyKey?: string,
  ): Promise<DocumentoTransporte> {
    return this.pedir<DocumentoTransporte>("/v1/transportes/cte-os/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}) },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/transportes/cte-os` — XML do CT-e OS (modelo 67) assinado, sem transmitir.
   *
   * O corpo é o `CTeOSIn` do OpenAPI.
   *
   * `idempotencyKey` (opcional): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo envio nem novo
   * número; com outro corpo, 409 `IDEMPOTENCIA_CONFLITO`.
   */
  async gerarCteOs(pedido: Record<string, unknown>, idempotencyKey?: string): Promise<string> {
    const resposta = await this.http(`${this.baseUrl}/v1/transportes/cte-os`, {
      method: "POST",
      headers: {
        ...this.cabecalhos(),
        "Content-Type": "application/json",
        ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}),
      },
      body: JSON.stringify(pedido),
    });
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.text();
  }

  /** `GET /v1/transportes/cte-os/{chave}` — situação do CT-e OS gravado neste tenant, com os eventos. */
  obterCteOs(chave: string): Promise<CteOsGravado> {
    return this.pedir<CteOsGravado>(`/v1/transportes/cte-os/${encodeURIComponent(chave)}`);
  }

  /**
   * `GET /v1/transportes/cte-os/{chave}/xml` — XML guardado do CT-e OS: o `cteOSProc` quando autorizado,
   * o CT-e OS assinado quando não.
   */
  async xmlCteOs(chave: string): Promise<string> {
    const resposta = await this.http(
      `${this.baseUrl}/v1/transportes/cte-os/${encodeURIComponent(chave)}/xml`,
      { headers: this.cabecalhos() },
    );
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.text();
  }

  /** `POST /v1/transportes/cte-os/{chave}/cancelar` — evento 110111 (cancelamento do CT-e OS). */
  cancelarCteOs(
    chave: string,
    justificativa: string,
    ambiente?: "homologacao" | "producao",
  ): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte-os/${encodeURIComponent(chave)}/cancelar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ justificativa, ambiente }),
      },
    );
  }

  /** `POST /v1/transportes/cte-os/{chave}/carta-correcao` — evento 110110 (carta de correção do CT-e OS). */
  cartaCorrecaoCteOs(
    chave: string,
    correcoes: CorrecaoTransporte[],
    ambiente?: "homologacao" | "producao",
  ): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte-os/${encodeURIComponent(chave)}/carta-correcao`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ correcoes, ambiente }),
      },
    );
  }

  /**
   * `POST /v1/nf3e/emitir` — emite a NF3e (modelo 66): numera, confere, assina, valida no XSD e transmite.
   *
   * O corpo é o `NF3eEmissaoIn` do OpenAPI (tributos prontos em `_cents`/`_ppm`). Exige `Idempotency-Key`: repetir a
   * **mesma** chave devolve a NF3e já gravada, sem novo envio.
   */
  emitirNf3e(pedido: Record<string, unknown>, idempotencyKey: string): Promise<Nf3e> {
    return this.pedir<Nf3e>("/v1/nf3e/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/nf3e/{chave}` — situação da NF3e gravada neste tenant, com os eventos. */
  obterNf3e(chave: string): Promise<Nf3e> {
    return this.pedir<Nf3e>(`/v1/nf3e/${encodeURIComponent(chave)}`);
  }

  /** `GET /v1/nf3e/{chave}/xml` — `nf3eProc` quando autorizada; a NF3e assinada quando não. */
  async xmlNf3e(chave: string): Promise<string> {
    const resposta = await this.obterBruto(`/v1/nf3e/${encodeURIComponent(chave)}/xml`);
    return resposta.text();
  }

  /** `GET /v1/nf3e/{chave}/pdf` — DANF3E gerado do XML guardado. */
  async pdfNf3e(chave: string): Promise<ArrayBuffer> {
    const resposta = await this.obterBruto(`/v1/nf3e/${encodeURIComponent(chave)}/pdf`);
    return resposta.arrayBuffer();
  }

  /** `POST /v1/nf3e/{chave}/consultar` — pergunta ao autorizador e grava o veredito com prova; nunca reenvia. */
  consultarNf3e(chave: string): Promise<Nf3e> {
    return this.pedir<Nf3e>(`/v1/nf3e/${encodeURIComponent(chave)}/consultar`, { method: "POST" });
  }

  /** `POST /v1/nf3e/{chave}/cancelar` — evento 110111 (cancelamento da NF3e). */
  cancelarNf3e(chave: string, justificativa: string): Promise<Nf3e> {
    return this.pedir<Nf3e>(`/v1/nf3e/${encodeURIComponent(chave)}/cancelar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ justificativa }),
    });
  }

  /** `POST /v1/transportes/cte/{chave}/cancelar` — evento de cancelamento do CT-e. */
  cancelarCte(
    chave: string,
    justificativa: string,
    ambiente: "homologacao" | "producao" = "homologacao",
  ): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/cancelar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ justificativa, ambiente }),
      },
    );
  }

  /**
   * `POST /v1/transportes/cte/{chave}/carta-correcao` — evento 110110 (carta de correção do CT-e).
   * Cada correção é um objeto `CorrecaoIn` (`grupo`, `campo`, `valor`, `item?`), como no CT-e OS.
   */
  cartaCorrecaoCte(
    chave: string,
    correcoes: CorrecaoTransporte[],
    ambiente: "homologacao" | "producao" = "homologacao",
  ): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/carta-correcao`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ correcoes, ambiente }),
      },
    );
  }

  /** `POST /v1/transportes/cte/{chave}/registro-multimodal` — evento 110160 (`RegistroMultimodalIn`: `registro`, `documento?`, `ambiente?`). */
  registroMultimodalCte(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/registro-multimodal`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/cte/{chave}/comprovante-entrega` — evento 110180 (`ComprovanteEntregaIn`; a imagem vai em Base64 e só serve ao hash). */
  comprovanteEntregaCte(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/comprovante-entrega`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/cte/{chave}/comprovante-entrega/cancelar` — evento 110181. */
  cancelarComprovanteEntregaCte(
    chave: string,
    protocoloComprovante: string,
    ambiente?: "homologacao" | "producao",
  ): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/comprovante-entrega/cancelar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ protocolo_comprovante: protocoloComprovante, ambiente }),
      },
    );
  }

  /** `POST /v1/transportes/cte/{chave}/insucesso-entrega` — evento 110190 (`InsucessoEntregaIn`). */
  insucessoEntregaCte(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/insucesso-entrega`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/cte/{chave}/insucesso-entrega/cancelar` — evento 110191. */
  cancelarInsucessoEntregaCte(
    chave: string,
    protocoloInsucesso: string,
    ambiente?: "homologacao" | "producao",
  ): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/insucesso-entrega/cancelar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ protocolo_insucesso: protocoloInsucesso, ambiente }),
      },
    );
  }

  /** `POST /v1/transportes/cte-os/{chave}/gtv` — evento 110170 (`GTVIn`: `guias`, `ambiente?`). */
  gtvCteOs(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte-os/${encodeURIComponent(chave)}/gtv`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/cte/{chave}/desacordo` — evento 610110 do tomador sobre CT-e recebido (`DesacordoIn`: `observacao`, `ambiente?`). */
  desacordoCte(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/desacordo`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/cte/{chave}/desacordo/cancelar` — evento 610111 (`protocolo_desacordo`). */
  cancelarDesacordoCte(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte/${encodeURIComponent(chave)}/desacordo/cancelar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/cte-os/{chave}/desacordo` — evento 610110 sobre CT-e OS recebido. */
  desacordoCteOs(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte-os/${encodeURIComponent(chave)}/desacordo`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/cte-os/{chave}/desacordo/cancelar` — evento 610111 sobre CT-e OS recebido. */
  cancelarDesacordoCteOs(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/cte-os/${encodeURIComponent(chave)}/desacordo/cancelar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/mdfe/{chave}/pagamento-operacao` — evento 110116 (`PagamentoOperacaoMDFeIn`). */
  pagamentoOperacaoMdfe(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/mdfe/${encodeURIComponent(chave)}/pagamento-operacao`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/mdfe/{chave}/alteracao-pagamento` — evento 110118 (`AlteracaoPagamentoMDFeIn`). */
  alteracaoPagamentoMdfe(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/mdfe/${encodeURIComponent(chave)}/alteracao-pagamento`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/mdfe/{chave}/confirmacao-servico` — evento 110117 do contratante sobre MDF-e recebido. */
  confirmacaoServicoMdfe(chave: string, corpo: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/mdfe/${encodeURIComponent(chave)}/confirmacao-servico`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(corpo),
      },
    );
  }

  /** `POST /v1/transportes/mdfe/{chave}/cancelar` — evento 110111 (cancelamento do MDF-e). */
  cancelarMdfe(chave: string, justificativa: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/mdfe/${encodeURIComponent(chave)}/cancelar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ justificativa }),
      },
    );
  }

  /**
   * `POST /v1/nfcom/emitir` — NFCom (modelo 62): confere, numera, gera, assina e transmite.
   *
   * O corpo é o `NFComEmitirIn` do OpenAPI (tags do leiaute com sufixo `_cents`/`_ppm`/`_dec`). `Idempotency-Key`
   * obrigatória: repetir a **mesma** chave com o mesmo corpo devolve o mesmo documento (`ja_existia`). Com `tipo_emissao: "2"` e
   * `contingencia: {dh_cont, justificativa}` a NFCom sai off-line (MOC §11), sem transmitir: depois,
   * `transmitirContingencia(chave)` até o fim do primeiro dia útil seguinte.
   */
  emitirNfcom(pedido: Record<string, unknown>, idempotencyKey: string): Promise<NFComOut> {
    return this.pedir<NFComOut>("/v1/nfcom/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/nfcom/{chave}/consultar` — consulta a NFCom no autorizador e completa a prova. */
  consultarNfcom(chave: string): Promise<NFComOut> {
    return this.pedir<NFComOut>(`/v1/nfcom/${encodeURIComponent(chave)}/consultar`, { method: "POST" });
  }

  /** `POST /v1/nfcom/{chave}/cancelar` — evento 110111 (único evento do emitente da NFCom). */
  cancelarNfcom(chave: string, justificativa: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfcom/${encodeURIComponent(chave)}/cancelar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ justificativa }),
    });
  }

  /** `GET /v1/nfcom/status-servico` — status do serviço de autorização da NFCom na UF (MOC §4.4); não emite. */
  statusNfcom(uf: string, ambiente: "homologacao" | "producao" = "homologacao"): Promise<StatusNFComOut> {
    const consulta = `uf=${encodeURIComponent(uf)}&ambiente=${encodeURIComponent(ambiente)}`;
    return this.pedir<StatusNFComOut>(`/v1/nfcom/status-servico?${consulta}`, { method: "GET" });
  }

  /** `POST /v1/nfcom/{chave}/vincular-pagamento` — evento 110300 (NT NFCom 2026.001 v1.01 §3). */
  vincularPagamentoNfcom(chave: string, pgto: PagamentoVinculado): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfcom/${encodeURIComponent(chave)}/vincular-pagamento`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pgto }),
    });
  }

  /** `POST /v1/nfcom/{chave}/cancelar-vinculacao` — evento 110301 (NT NFCom 2026.001 v1.01 §4). */
  cancelarVinculacaoNfcom(chave: string, protocoloVinculacao: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfcom/${encodeURIComponent(chave)}/cancelar-vinculacao`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ protocolo_vinculacao: protocoloVinculacao }),
    });
  }

  /**
   * `POST /v1/nfag/emitir` — NFAg (modelo 75): confere, numera, gera, assina e transmite (ou, com
   * `tipo_emissao: "2"` e `contingencia`, emite off-line sem transmitir, MOC NFAg §11). `Idempotency-Key` obrigatória, como em `emitirNfcom`.
   */
  emitirNfag(pedido: Record<string, unknown>, idempotencyKey: string): Promise<NFAgOut> {
    return this.pedir<NFAgOut>("/v1/nfag/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/nfag/{chave}/consultar` — consulta a NFAg no autorizador e completa a prova. */
  consultarNfag(chave: string): Promise<NFAgOut> {
    return this.pedir<NFAgOut>(`/v1/nfag/${encodeURIComponent(chave)}/consultar`, { method: "POST" });
  }

  /** `GET /v1/nfag/status-servico` — status do serviço de autorização da NFAg na UF. */
  statusNfag(uf: string, ambiente: "homologacao" | "producao" = "homologacao"): Promise<StatusNFAg> {
    const consulta = new URLSearchParams({ uf, ambiente });
    return this.pedir<StatusNFAg>(`/v1/nfag/status-servico?${consulta.toString()}`);
  }

  /** `POST /v1/nfag/{chave}/cancelar` — evento 110111. */
  cancelarNfag(chave: string, justificativa: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfag/${encodeURIComponent(chave)}/cancelar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ justificativa }),
    });
  }

  /** `POST /v1/nfag/{chave}/vincular-pagamento` — evento 110300 (NT 2026.001 v1.01 §3). */
  vincularPagamentoNfag(chave: string, pgto: PagamentoVinculado): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfag/${encodeURIComponent(chave)}/vincular-pagamento`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pgto }),
    });
  }

  /** `POST /v1/nfag/{chave}/cancelar-vinculacao` — evento 110301 (NT 2026.001 v1.01 §4). */
  cancelarVinculacaoNfag(chave: string, protocoloVinculacao: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfag/${encodeURIComponent(chave)}/cancelar-vinculacao`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ protocolo_vinculacao: protocoloVinculacao }),
    });
  }

  /**
   * `POST /v1/nfgas/emitir` — NFGás (modelo 76): confere, numera, gera, assina e transmite (ou, com
   * `tipo_emissao: "2"` e `contingencia`, emite off-line sem transmitir, MOC NFGas §11). `Idempotency-Key` obrigatória, como em `emitirNfcom`.
   */
  emitirNfgas(pedido: Record<string, unknown>, idempotencyKey: string): Promise<NFGasOut> {
    return this.pedir<NFGasOut>("/v1/nfgas/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/nfgas/{chave}/consultar` — consulta a NFGás no autorizador e completa a prova. */
  consultarNfgas(chave: string): Promise<NFGasOut> {
    return this.pedir<NFGasOut>(`/v1/nfgas/${encodeURIComponent(chave)}/consultar`, { method: "POST" });
  }

  /** `GET /v1/nfgas/status-servico` — status do serviço de autorização da NFGás na UF. */
  statusNfgas(uf: string, ambiente: "homologacao" | "producao" = "homologacao"): Promise<StatusNFGas> {
    const consulta = new URLSearchParams({ uf, ambiente });
    return this.pedir<StatusNFGas>(`/v1/nfgas/status-servico?${consulta.toString()}`);
  }

  /** `POST /v1/nfgas/{chave}/cancelar` — evento 110111. */
  cancelarNfgas(chave: string, justificativa: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfgas/${encodeURIComponent(chave)}/cancelar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ justificativa }),
    });
  }

  /** `POST /v1/nfgas/{chave}/vincular-pagamento` — evento 110300 (NT 2026.001 v1.01 §3). */
  vincularPagamentoNfgas(chave: string, pgto: PagamentoVinculado): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfgas/${encodeURIComponent(chave)}/vincular-pagamento`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pgto }),
    });
  }

  /** `POST /v1/nfgas/{chave}/cancelar-vinculacao` — evento 110301 (NT 2026.001 v1.01 §4). */
  cancelarVinculacaoNfgas(chave: string, protocoloVinculacao: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(`/v1/nfgas/${encodeURIComponent(chave)}/cancelar-vinculacao`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ protocolo_vinculacao: protocoloVinculacao }),
    });
  }

  /**
   * `POST /v1/dce/emitir` — DC-e (modelo 99): confere, numera, gera, assina e transmite (ou, com
   * `contingencia_offline`, gera sem transmitir).
   *
   * O corpo é o `DCeEmitirIn` do OpenAPI (`emissor` + `documento` com as tags do leiaute e sufixo `_cents`/`_dec`;
   * `documento.emit.condicao` declara o enquadramento do remetente, regra C02-30). Exige `Idempotency-Key`: repetir
   * a **mesma** chave devolve a DC-e já gravada, sem novo envio.
   */
  emitirDce(pedido: Record<string, unknown>, idempotencyKey: string): Promise<DCeOut> {
    return this.pedir<DCeOut>("/v1/dce/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/dce` — gera e assina a DC-e em homologação (`DCeIn`), sem transmitir; devolve o XML. */
  async gerarDce(pedido: Record<string, unknown>): Promise<string> {
    const resposta = await this.obterBruto("/v1/dce", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
    return resposta.text();
  }

  /** `GET /v1/dce/status` — serviço do Ambiente Nacional da DCe para a UF. */
  statusDce(uf: string, ambiente: "homologacao" | "producao" = "homologacao"): Promise<StatusDCe> {
    const parametros = new URLSearchParams({ uf, ambiente });
    return this.pedir<StatusDCe>(`/v1/dce/status?${parametros.toString()}`);
  }

  /** `GET /v1/dce/{chave}` — situação da DC-e gravada, sem ir ao autorizador. */
  obterDce(chave: string): Promise<DCeOut> {
    return this.pedir<DCeOut>(`/v1/dce/${encodeURIComponent(chave)}`);
  }

  /** `GET /v1/dce/{chave}/xml` — `dceProc` guardado (409 sem autorização). */
  async xmlDce(chave: string): Promise<string> {
    const resposta = await this.obterBruto(`/v1/dce/${encodeURIComponent(chave)}/xml`);
    return resposta.text();
  }

  /** `GET /v1/dce/{chave}/dace` — DACE em PDF, gerada do XML guardado. */
  async daceDce(chave: string, modelo: "completa" | "resumida" = "completa"): Promise<ArrayBuffer> {
    const resposta = await this.obterBruto(
      `/v1/dce/${encodeURIComponent(chave)}/dace?modelo=${modelo}`,
    );
    return resposta.arrayBuffer();
  }

  /** `POST /v1/dce/{chave}/consultar` — consulta a DC-e no autorizador e completa a prova. */
  consultarDce(chave: string): Promise<DCeOut> {
    return this.pedir<DCeOut>(`/v1/dce/${encodeURIComponent(chave)}/consultar`, { method: "POST" });
  }

  /** `POST /v1/dce/{chave}/cancelar` — evento 110111 (único da DC-e); `aceito` só com o `procEventoDCe` gravado. */
  cancelarDce(chave: string, justificativa: string): Promise<EventoDCe> {
    return this.pedir<EventoDCe>(`/v1/dce/${encodeURIComponent(chave)}/cancelar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ justificativa }),
    });
  }

  /**
   * `POST /v1/transportes/mdfe/{chave}/encerrar` — evento 110112 (encerramento do MDF-e).
   * `dataEncerramento` é `AAAA-MM-DD`; omitida, a API usa o dia corrente em Brasília.
   */
  encerrarMdfe(
    chave: string,
    municipioIbge: string,
    dataEncerramento?: string,
  ): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/mdfe/${encodeURIComponent(chave)}/encerrar`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          municipio_ibge: municipioIbge,
          ...(dataEncerramento ? { data_encerramento: dataEncerramento } : {}),
        }),
      },
    );
  }

  /** `POST /v1/transportes/mdfe/{chave}/condutores` — evento 110114 (inclusão de condutor). */
  incluirCondutorMdfe(chave: string, nome: string, cpf: string): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/mdfe/${encodeURIComponent(chave)}/condutores`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ nome, cpf }),
      },
    );
  }

  /** `POST /v1/transportes/mdfe/{chave}/dfe` — evento 110115 (`InclusaoDFeMDFeIn`). */
  incluirDfeMdfe(chave: string, pedido: Record<string, unknown>): Promise<EventoTransporte> {
    return this.pedir<EventoTransporte>(
      `/v1/transportes/mdfe/${encodeURIComponent(chave)}/dfe`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(pedido),
      },
    );
  }

  /**
   * `GET /v1/transportes/mdfe/nao-encerrados?uf=&ambiente=&cnpj=` — MDF-e do emitente ainda não
   * encerrados no autorizador (`MDFeConsNaoEnc`). `cnpj` omitido vale o do certificado ativo.
   */
  naoEncerradosMdfe(
    uf: string,
    ambiente: "1" | "2" = "2",
    cnpj?: string,
  ): Promise<{
    cnpj: string;
    ambiente: string;
    cstat: string;
    motivo: string | null;
    uf_atendimento: string | null;
    situacao: "localizados" | "nenhum" | "rejeitado";
    nao_encerrados: Array<{ chave: string; protocolo: string }>;
  }> {
    const parametros = new URLSearchParams({ uf, ambiente, ...(cnpj ? { cnpj } : {}) });
    return this.pedir(`/v1/transportes/mdfe/nao-encerrados?${parametros.toString()}`);
  }

  /**
   * `POST /v1/transportes/mdfe/distribuicao/consultar` — um lote da distribuição DF-e do MDF-e.
   *
   * Sem `nsu`, continua do último NSU gravado (`distNSU`); com `nsu`, fecha uma lacuna (`consNSU`).
   * Espera mandada pelo autorizador volta como `DISTRIBUICAO_EM_ESPERA` (429), com `proxima_consulta_em`.
   */
  consultarDistribuicaoMdfe(pedido: {
    uf: string;
    ambiente?: "1" | "2";
    cnpj?: string;
    nsu?: string;
  }): Promise<{
    cnpj: string;
    ambiente: string;
    modo: "distNSU" | "consNSU";
    cstat: string;
    motivo: string | null;
    ultimo_nsu: string;
    max_nsu: string;
    documentos_gravados: number;
    documentos_repetidos: number;
    lacunas: string[];
    proxima_consulta_em: string | null;
    motivo_espera: string | null;
    deve_continuar: boolean;
  }> {
    return this.pedir("/v1/transportes/mdfe/distribuicao/consultar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/transportes/mdfe/distribuicao/recebidos` — MDF-e e eventos recebidos, do NSU mais recente. */
  recebidosDistribuicaoMdfe(
    filtro: { ambiente?: "1" | "2"; cnpj?: string; limite?: number } = {},
  ): Promise<{ total: number; documentos: Array<Record<string, unknown>> }> {
    const parametros = new URLSearchParams({ limite: String(filtro.limite ?? 20) });
    if (filtro.ambiente) parametros.set("ambiente", filtro.ambiente);
    if (filtro.cnpj) parametros.set("cnpj", filtro.cnpj);
    return this.pedir(`/v1/transportes/mdfe/distribuicao/recebidos?${parametros.toString()}`);
  }

  /** `GET /v1/transportes/mdfe/distribuicao/controle` — último NSU, lacunas e espera por interessado. */
  controleDistribuicaoMdfe(ambiente?: "1" | "2"): Promise<{
    controles: Array<{
      cnpj: string;
      ambiente: string;
      ultimo_nsu: string;
      max_nsu: string;
      lacunas: string[];
      proxima_consulta_em: string | null;
      motivo_espera: string | null;
      ultimo_cstat: string | null;
    }>;
  }> {
    const sufixo = ambiente ? `?ambiente=${ambiente}` : "";
    return this.pedir(`/v1/transportes/mdfe/distribuicao/controle${sufixo}`);
  }

  /** `GET /v1/transportes/status?documento=&uf=&ambiente=` — situação do serviço por UF. */
  statusTransporte(
    documento: "cte" | "mdfe",
    uf: string,
    ambiente: "1" | "2" = "2",
  ): Promise<Record<string, unknown>> {
    const parametros = new URLSearchParams({ documento, uf, ambiente });
    return this.pedir<Record<string, unknown>>(
      `/v1/transportes/status?${parametros.toString()}`,
    );
  }

  /** `GET /v1/erros` — catálogo com causa e ação, opcionalmente filtrado por origem. */
  catalogoErros(origem?: string): Promise<ErroCatalogo[]> {
    const sufixo = origem ? `?origem=${encodeURIComponent(origem)}` : "";
    return this.pedir<ErroCatalogo[]>(`/v1/erros${sufixo}`);
  }

  /** `GET /v1/erros/{codigo}` — detalhe de um código do catálogo. */
  erro(codigo: string): Promise<ErroCatalogo> {
    return this.pedir<ErroCatalogo>(`/v1/erros/${encodeURIComponent(codigo)}`);
  }

  /**
   * `GET /v1/cadastro/credenciamento/{uf}` — passo a passo da UF para um documento.
   *
   * `conferido: false` significa roteiro **genérico**: a tela deve avisar. `exige_acao_da_software_house`
   * (PR, SC e PA) significa que a ação é da software house, não do cliente.
   */
  roteiroCredenciamento(uf: string, documento = "55"): Promise<RoteiroCredenciamento> {
    return this.pedir<RoteiroCredenciamento>(
      `/v1/cadastro/credenciamento/${encodeURIComponent(uf)}?documento=${documento}`,
    );
  }

  /** `GET /v1/cadastro/credenciamento` — UFs com roteiro próprio e estado de cada uma. */
  async ufsCredenciamento(): Promise<Array<{ uf: string; status: string; exige_acao_da_software_house: boolean; documentos: string[] }>> {
    return this.pedir(`/v1/cadastro/credenciamento`);
  }

  /** `GET /v1/cadastro/nfse/cobertura` — quantos municípios o padrão nacional atende. */
  coberturaNfse(): Promise<{ total: number; atendidos_padrao_nacional: number; dependem_de_driver_municipal: number }> {
    return this.pedir("/v1/cadastro/nfse/cobertura");
  }

  /** `GET /v1/cadastro/nfse/municipios` — municípios da UF, priorizados por adesão e população. */
  municipiosNfse(uf: string, limite = 50): Promise<MunicipioNfse[]> {
    return this.pedir<MunicipioNfse[]>(
      `/v1/cadastro/nfse/municipios?uf=${encodeURIComponent(uf)}&limite=${limite}`,
    );
  }

  /**
   * `POST /v1/nfe/dfe/consultar` — consulta o Ambiente Nacional e grava o que voltou.
   *
   * Informe **um** modo: `ult_nsu`, `nsu` ou `chave`. `consumo_indevido` verdadeiro significa **não repetir
   * agora**.
   */
  consultarDfe(pedido: {
    ult_nsu?: string;
    nsu?: string;
    chave?: string;
    ambiente?: "1" | "2";
  }): Promise<{
    cstat: string;
    motivo: string | null;
    ultimo_nsu: string;
    max_nsu: string;
    documentos_gravados: number;
    documentos_repetidos: number;
    lacunas: string[];
    lacunas_total: number;
    lacunas_truncadas: boolean;
    consumo_indevido: boolean;
    deve_continuar: boolean;
  }> {
    return this.pedir("/v1/nfe/dfe/consultar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/nfe/{chave}/manifestar` — manifestação do destinatário.
   *
   * `210200` confirmação, `210210` **ciência**, `210220` desconhecimento, `210240` não realizada. `justificativa`
   * é obrigatória só nos dois últimos.
   */
  manifestar(
    chave: string,
    pedido: { tipo: "210200" | "210210" | "210220" | "210240"; justificativa?: string; ambiente?: "1" | "2" },
  ): Promise<ManifestacaoRegistrada> {
    return this.pedir<ManifestacaoRegistrada>(`/v1/nfe/${chave}/manifestar`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/nfe/{chave}/eventos-rtc` — evento da reforma (IBS/CBS) na nota já emitida.
   *
   * `112110` efetivo pagamento, `112120` importação ALC/ZFM, `112130` perecimento no transporte,
   * `112140` fornecimento não realizado, `112150` nova previsão de entrega.
   */
  eventoRtc(
    chave: string,
    pedido: {
      tipo: "112110" | "112120" | "112130" | "112140" | "112150";
      numero_item?: string;
      quantidade?: string;
      unidade?: string;
      valor_ibs?: string;
      valor_cbs?: string;
      valor_ibs_estorno?: string;
      valor_cbs_estorno?: string;
      ind_quitacao?: string;
      data_previsao_entrega?: string;
      ambiente?: "1" | "2";
    },
  ): Promise<EventoRtcRegistrado> {
    return this.pedir<EventoRtcRegistrado>(
      `/v1/nfe/${encodeURIComponent(chave)}/eventos-rtc`,
      {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v1/nfe/{chave}/eventos-rtc` — histórico dos eventos da reforma registrados. */
  eventosRtc(chave: string): Promise<{
    chave: string;
    eventos: Array<{
      chave: string;
      tipo_evento: string;
      sequencia: number;
      cstat: string;
      motivo: string | null;
      protocolo: string | null;
      registrado_em: string;
    }>;
  }> {
    return this.pedir(`/v1/nfe/${encodeURIComponent(chave)}/eventos-rtc`);
  }

  /** `GET /v1/nfe/{chave}/manifestacoes` — histórico do que já foi registrado. */
  manifestacoes(chave: string): Promise<{
    chave: string;
    manifestacoes: Array<{
      chave: string;
      tipo_evento: string;
      sequencia: number;
      cstat: string;
      motivo: string | null;
      protocolo: string | null;
      registrada_em: string;
    }>;
  }> {
    return this.pedir(`/v1/nfe/${chave}/manifestacoes`);
  }

  /**
   * `GET /v1/nfe/dfe/recebidos` — documentos recebidos por distribuição DF-e.
   *
   * O `xml` volta **descomprimido**; `schema` diz se é resumo, nota inteira ou evento.
   */
  recebidosDfe(limite = 20): Promise<{ total: number; documentos: DocumentoRecebido[] }> {
    return this.pedir(`/v1/nfe/dfe/recebidos?limite=${limite}`);
  }

  /**
   * `GET /v1/nfe/dfe/controle` — último NSU e **lacunas** a fechar antes de confiar na lista.
   */
  controleDfe(): Promise<{
    ultimo_nsu: string;
    max_nsu: string;
    lacunas: string[];
    lacunas_total: number;
    lacunas_truncadas: boolean;
  }> {
    return this.pedir("/v1/nfe/dfe/controle");
  }

  /**
   * `POST /v1/tributario/simular` — prévia item a item com memória, antes de emitir.
   *
   * As alíquotas são **informadas por você**: o motor não define alíquota.
   */
  simularDocumento(pedido: {
    itens: Array<{
      descricao?: string;
      quantidade: string | number;
      valor_unitario: string | number;
      base?: string | number;
    }>;
    tributos: Array<{ tributo: string; aliquota: string | number }>;
  }): Promise<SimulacaoDocumento> {
    return this.pedir<SimulacaoDocumento>("/v1/tributario/simular", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/tributario/simples/previa` — Simples Nacional pela tabela oficial da LC 123.
   *
   * Valores em texto decimal. Combinação sem regra extraída volta 422 `SIMPLES_NAO_SUPORTADO` (com
   * `motivo` e `fonte_faltante`); competência fora da tabela, `SIMPLES_SEM_TABELA_VIGENTE`.
   */
  previaSimples(pedido: {
    anexo: string;
    competencia: string;
    rbt12: string;
    receita_mes: string;
  }): Promise<PreviaSimples> {
    return this.pedir<PreviaSimples>("/v1/tributario/simples/previa", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/tributario/simples/apuracao` — o mês do Simples com a receita segregada por estabelecimento,
   * atividade e qualificação de cada tributo.
   *
   * Valores em texto decimal. Sem a folha que o Fator R pede, `situacao` é `pendente` e os totais são `null`.
   */
  apurarSimples(pedido: Record<string, unknown>): Promise<ApuracaoSimples> {
    return this.pedir<ApuracaoSimples>("/v1/tributario/simples/apuracao", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/tributario/regime/calcular` — tributos do item por regime (Presumido, Real, Simples e MEI).
   *
   * Valores e alíquotas em texto decimal (alíquota em percentual: `"18"` = 18%). Cada tributo volta
   * `calculado` (base, alíquota, valor, fundamento, passos e fontes com sha256), `pendente` (com `motivo`
   * e `fonte_faltante`) ou `nao_aplicavel` (com o dispositivo), nunca zero no lugar do dado que falta.
   * `grupos_nfe` traz os grupos do item no formato do pedido `/v2` (inclusive ICMSSN201/202 e IBSCBS).
   * O que o Simples ou o MEI recolhe no DAS volta 422 `TRIBUTO_NAO_SUPORTADO`.
   */
  calcularPorRegime(pedido: Record<string, unknown>): Promise<CalculoPorRegime> {
    return this.pedir<CalculoPorRegime>("/v1/tributario/regime/calcular", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/tributario/calcular` — aritmética com memória de cálculo.
   *
   * `aliquota` é **percentual**: `18` = 18%. A resposta traz `modo` e `fonte_*`.
   */
  calcularTributo(pedido: {
    tributo: string;
    base: string | number;
    aliquota: string | number;
  }): Promise<CalculoTributo> {
    return this.pedir<CalculoTributo>("/v1/tributario/calcular", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        tributo: pedido.tributo,
        base: String(pedido.base),
        aliquota: String(pedido.aliquota),
      }),
    });
  }

  /** `GET /v1/tributario/codigos/{grupo}` — códigos oficiais do grupo. */
  codigosFiscais(grupo: string, tag = "CST"): Promise<{ tag: string; grupo: string; codigos: string[] }> {
    return this.pedir(`/v1/tributario/codigos/${encodeURIComponent(grupo)}?tag=${tag}`);
  }

  /** `GET /v1/tributario/grupos` — grupos de código disponíveis (lista). */
  gruposFiscais(tag = "CST"): Promise<string[]> {
    return this.pedir<string[]>(`/v1/tributario/grupos?tag=${tag}`);
  }

  /** `POST /v1/nfe/inutilizacao` — inutiliza faixa de numeração. `cStat 102` = homologada. */
  inutilizarNumeracao(pedido: {
    uf: string;
    ano: string;
    serie: number;
    numero_inicial: number;
    numero_final: number;
    justificativa: string;
    modelo?: string;
    ambiente?: "homologacao" | "producao";
  }): Promise<NfeInutilizacao> {
    return this.pedir<NfeInutilizacao>("/v1/nfe/inutilizacao", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `GET /v1/transportes/consulta` — consulta por chave de CT-e/MDF-e e reconcilia o documento.
   */
  consultarTransporte(
    documento: "cte" | "cteos" | "mdfe",
    chave: string,
    uf: string,
    ambiente = "2",
  ): Promise<Record<string, unknown>> {
    const query = new URLSearchParams({ documento, chave, uf, ambiente });
    return this.pedir<Record<string, unknown>>(
      `/v1/transportes/consulta?${query.toString()}`,
    );
  }

  /**
   * `POST /v1/transportes/cte` — XML do CT-e assinado (`application/xml`), sem transmitir.
   *
   * O corpo é o `CTeIn` do OpenAPI.
   *
   * `idempotencyKey` (opcional): a mesma chave com o mesmo corpo devolve o mesmo documento, sem novo número; com
   * outro corpo, 409 `IDEMPOTENCIA_CONFLITO`.
   */
  async gerarCte(pedido: Record<string, unknown>, idempotencyKey?: string): Promise<string> {
    const resposta = await this.http(`${this.baseUrl}/v1/transportes/cte`, {
      method: "POST",
      headers: {
        ...this.cabecalhos(),
        "Content-Type": "application/json",
        ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}),
      },
      body: JSON.stringify(pedido),
    });
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.text();
  }

  /** `POST /v1/transportes/mdfe` — XML do MDF-e assinado (`application/xml`), sem transmitir. `idempotencyKey` é opcional. */
  async gerarMdfe(pedido: Record<string, unknown>, idempotencyKey?: string): Promise<string> {
    const resposta = await this.http(`${this.baseUrl}/v1/transportes/mdfe`, {
      method: "POST",
      headers: {
        ...this.cabecalhos(),
        "Content-Type": "application/json",
        ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}),
      },
      body: JSON.stringify(pedido),
    });
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.text();
  }

  /** `GET /v1/contingencia` — documentos em contingência, com prazo e situação. */
  listarContingencias(
    filtro: { status?: Contingencia["status"]; modelo?: "55" | "57" | "58" | "65" | "67" } = {},
  ): Promise<Contingencia[]> {
    const parametros = new URLSearchParams();
    if (filtro.status) parametros.set("status", filtro.status);
    if (filtro.modelo) parametros.set("modelo", filtro.modelo);
    const sufixo = parametros.toString() ? `?${parametros.toString()}` : "";
    return this.pedir<Contingencia[]>(`/v1/contingencia${sufixo}`);
  }

  /** `GET /v1/contingencia/{chave}`. */
  consultarContingencia(chave: string): Promise<Contingencia> {
    return this.pedir<Contingencia>(`/v1/contingencia/${encodeURIComponent(chave)}`);
  }

  /**
   * `POST /v1/contingencia/{chave}/transmitir` — envia ao autorizador normal o documento emitido sem
   * autorização (NFC-e off-line, NF-e EPEC, MDF-e off-line), com a mesma chave. Repetir é seguro.
   */
  transmitirContingencia(chave: string): Promise<TransmissaoContingencia> {
    return this.pedir<TransmissaoContingencia>(
      `/v1/contingencia/${encodeURIComponent(chave)}/transmitir`,
      { method: "POST" },
    );
  }

  /** `POST /v1/contingencia/{chave}/epec` — (re)envia o EPEC da NF-e ao Ambiente Nacional. */
  reenviarEpec(chave: string): Promise<Contingencia> {
    return this.pedir<Contingencia>(`/v1/contingencia/${encodeURIComponent(chave)}/epec`, {
      method: "POST",
    });
  }

  /** `GET /v1/contingencia/{chave}/representacao` — DANFE/DANFE NFC-e/DACTE/DACTE OS/DAMDFE em contingência. */
  async representacaoContingencia(
    chave: string,
    via: "consumidor" | "estabelecimento" = "consumidor",
  ): Promise<ArrayBuffer> {
    const resposta = await this.http(
      `${this.baseUrl}/v1/contingencia/${encodeURIComponent(chave)}/representacao?via=${via}`,
      { headers: this.cabecalhos() },
    );
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.arrayBuffer();
  }

  /** `GET /v1/nfe/{chave}/danfe` — PDF do DANFE; só documento autorizado. */
  async danfeNfe(chave: string): Promise<ArrayBuffer> {
    const resposta = await this.http(`${this.baseUrl}/v1/nfe/${encodeURIComponent(chave)}/danfe`, {
      headers: this.cabecalhos(),
    });
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta.arrayBuffer();
  }

  /**
   * `POST /v2/recebidos/sincronizar` — um lote da distribuição DF-e (NF-e, MDF-e ou CT-e): `distNSU` a partir do
   * controle, ou `nsu` (consNSU) de uma lacuna. Na espera de uma hora gravada (NT 2014.002 e NT MDF-e 2015.002,
   * §3.5; NT CT-e 2015.002, §2.5) vem 429 `DISTRIBUICAO_EM_ESPERA` com `proxima_consulta_em`, sem consultar o
   * Ambiente Nacional. Com `modelo: "cte"`, `uf_autor` é obrigatória (o pedido do CT-e exige `cUFAutor`); nos
   * outros modelos ela é recusada (422 `PEDIDO_INVALIDO`).
   */
  sincronizarRecebidos(
    pedido: {
      modelo?: ModeloRecebido;
      ambiente?: AmbienteRecebido;
      interessado?: string;
      nsu?: string;
      uf_autor?: UfAutor;
    } = {},
  ): Promise<SincronizacaoRecebidos> {
    return this.pedir<SincronizacaoRecebidos>("/v2/recebidos/sincronizar", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v2/{modelo}/documentos` — emite pelo contrato v2. A `referencia` do pedido é a chave de idempotência:
   * repetir o mesmo corpo devolve o mesmo documento, sem novo envio. A rejeição da autoridade não é erro: vem em
   * `estado` e `rejeicao`.
   */
  emitirV2(
    modelo: ModeloV2,
    pedido: { referencia: string } & Record<string, unknown>,
  ): Promise<DocumentoV2> {
    return this.pedir<DocumentoV2>(`/v2/${modelo}/documentos`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": pedido.referencia },
      body: JSON.stringify(pedido),
    });
  }

  /** `GET /v2/{modelo}/documentos/{referencia}` — estado com a prova, sem ir à autoridade. */
  documentoV2(modelo: ModeloV2, referencia: string): Promise<DocumentoV2> {
    return this.pedir<DocumentoV2>(`/v2/${modelo}/documentos/${encodeURIComponent(referencia)}`);
  }

  /** `POST /v2/{modelo}/documentos/{referencia}/reconsultar` — pergunta à autoridade; nunca reenvia. */
  reconsultarV2(modelo: ModeloV2, referencia: string): Promise<DocumentoV2> {
    return this.pedir<DocumentoV2>(`/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/reconsultar`, {
      method: "POST",
    });
  }

  /** `GET /v2/{modelo}/documentos/{referencia}/xml` — o XML com a prova; sem ela é 409. */
  async xmlV2(modelo: ModeloV2, referencia: string): Promise<string> {
    const resposta = await this.obterBruto(`/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/xml`);
    return resposta.text();
  }

  /** `GET /v2/{modelo}/documentos/{referencia}/pdf` — a representação impressa do modelo. */
  async pdfV2(modelo: ModeloV2, referencia: string): Promise<ArrayBuffer> {
    const resposta = await this.obterBruto(`/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/pdf`);
    return resposta.arrayBuffer();
  }

  /**
   * `POST /v2/{modelo}/documentos/{referencia}/eventos` — cancelamento, carta de correção, encerramento... (os tipos
   * de cada modelo estão em `GET /v2/capacidades`). Repetir a mesma `idempotencia` não reenvia.
   */
  pedirEventoV2(
    modelo: ModeloV2,
    referencia: string,
    evento: { tipo: string; idempotencia: string; dados?: Record<string, unknown> },
  ): Promise<EventoV2> {
    return this.pedir<EventoV2>(`/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/eventos`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(evento),
    });
  }

  /** `GET /v2/{modelo}/documentos/{referencia}/eventos` — linha do tempo, com prova e recusas. */
  eventosV2(modelo: ModeloV2, referencia: string): Promise<EventoV2[]> {
    return this.pedir<EventoV2[]>(`/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/eventos`);
  }

  /** `POST /v2/{modelo}/documentos/{referencia}/eventos/{idempotencia}/reconsultar` — decide o evento incerto. */
  reconsultarEventoV2(
    modelo: ModeloV2,
    referencia: string,
    idempotencia: string,
  ): Promise<EventoV2> {
    return this.pedir<EventoV2>(
      `/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(idempotencia)}/reconsultar`,
      { method: "POST" },
    );
  }

  /** `GET /v2/{modelo}/documentos/{referencia}/eventos/{tipo}/{sequencia}/xml` — o evento com o protocolo. */
  async xmlEventoV2(
    modelo: ModeloV2,
    referencia: string,
    tipo: string,
    sequencia = 1,
  ): Promise<string> {
    const resposta = await this.obterBruto(
      `/v2/${modelo}/documentos/${encodeURIComponent(referencia)}/eventos/${encodeURIComponent(tipo)}/${sequencia}/xml`,
    );
    return resposta.text();
  }

  /**
   * `POST /v2/vendas` — registra a venda; a regra da empresa (`PUT /v1/me/regras-documento`) decide NF-e, NFC-e ou
   * NFS-e e quando emitir. Idempotente pela `referencia` (vai também no `Idempotency-Key`): repetir devolve a mesma
   * venda; corpo diferente é 409 `IDEMPOTENCIA_CONFLITO`.
   */
  registrarVenda(venda: { referencia: string } & Record<string, unknown>): Promise<Venda> {
    return this.pedir<Venda>("/v2/vendas", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": venda.referencia },
      body: JSON.stringify(venda),
    });
  }

  /** `POST /v2/vendas/{referencia}/pagamento-confirmado` — gatilho de emissão; repetir não emite de novo. */
  confirmarPagamento(referencia: string): Promise<Venda> {
    return this.pedir<Venda>(`/v2/vendas/${encodeURIComponent(referencia)}/pagamento-confirmado`, {
      method: "POST",
    });
  }

  /** `GET /v2/vendas/{referencia}` — a venda, a regra que decidiu e o estado do documento. */
  venda(referencia: string): Promise<Venda> {
    return this.pedir<Venda>(`/v2/vendas/${encodeURIComponent(referencia)}`);
  }

  /** `GET /v2/preflight` — o que falta para emitir; `pronto` é falso se algum item bloqueia. */
  preflight(consulta: {
    modelo: "nfe" | "nfce" | "nfse";
    ambiente: "simulacao" | "homologacao" | "producao";
    cnpj: string;
    uf?: string;
    municipio?: string;
    serie?: number;
  }): Promise<{
    modelo: string;
    ambiente: string;
    cnpj: string;
    uf: string;
    municipio: string | null;
    pronto: boolean;
    itens: ItemPreflight[];
  }> {
    const parametros = new URLSearchParams();
    for (const [nome, valor] of Object.entries(consulta)) {
      if (valor !== undefined) parametros.set(nome, String(valor));
    }
    return this.pedir(`/v2/preflight?${parametros.toString()}`);
  }

  /** `GET /v2/recebidos` — um item por chave, em ordem de NSU; siga `proximo_cursor` até `null`. */
  recebidos(
    filtros: {
      modelo?: ModeloRecebido;
      cursor?: string;
      limite?: number;
      ambiente?: AmbienteRecebido;
      interessado?: string;
      emitente?: string;
      situacao?: Recebido["situacao"];
      manifestacao?: ManifestacaoRecebido | "nenhuma";
      tipo?: Recebido["tipo"];
      emitido_de?: string;
      emitido_ate?: string;
    } = {},
  ): Promise<{
    itens: Recebido[];
    proximo_cursor: string | null;
    lacunas: Array<{ interessado: string; ambiente: AmbienteRecebido; nsu: string }>;
    completo: boolean;
  }> {
    const parametros = new URLSearchParams();
    for (const [nome, valor] of Object.entries(filtros)) {
      if (valor !== undefined) parametros.set(nome, String(valor));
    }
    const sufixo = parametros.toString() ? `?${parametros.toString()}` : "";
    return this.pedir(`/v2/recebidos${sufixo}`);
  }

  /** `GET /v2/recebidos/controle` — último NSU, maior NSU, lacunas e espera por interessado e ambiente. */
  controleRecebidos(filtros: { modelo?: ModeloRecebido } & EscopoRecebido = {}): Promise<{
    controles: Array<{
      interessado: string;
      ambiente: AmbienteRecebido;
      ultimo_nsu: string;
      max_nsu: string;
      lacunas: string[];
      proxima_consulta_em: string | null;
      motivo_espera: "sem_documentos" | "consumo_indevido" | null;
      ultimo_cstat: string | null;
      completo: boolean;
    }>;
  }> {
    const parametros = new URLSearchParams(filtros as Record<string, string>);
    const sufixo = parametros.toString() ? `?${parametros.toString()}` : "";
    return this.pedir(`/v2/recebidos/controle${sufixo}`);
  }

  /** `GET /v2/recebidos/{chave}` — detalhe estruturado com os eventos distribuídos. */
  recebido(chave: string, escopo: EscopoRecebido = {}): Promise<RecebidoDetalhe> {
    const sufixo = this.escopoRecebido(escopo);
    return this.pedir<RecebidoDetalhe>(`/v2/recebidos/${encodeURIComponent(chave)}${sufixo}`);
  }

  /**
   * `GET /v2/recebidos/{chave}/xml` — `nfeProc`/`mdfeProc`/`cteProc`/`cteOSProc` recebido; só resumo é 409
   * `RECEBIDO_SEM_XML_COMPLETO`.
   */
  async xmlRecebido(chave: string, escopo: EscopoRecebido = {}): Promise<string> {
    const caminho = `/v2/recebidos/${encodeURIComponent(chave)}/xml${this.escopoRecebido(escopo)}`;
    const resposta = await this.obterBruto(caminho);
    return resposta.text();
  }

  /**
   * `GET /v2/recebidos/{chave}/pdf` — DANFE, DAMDFE, DACTE ou DACTE OS (pelo modelo da chave) do recebido completo;
   * só resumo é 409, nunca PDF em branco.
   */
  async pdfRecebido(
    chave: string,
    opcoes: EscopoRecebido & { formato?: "a4" | "simplificado" } = {},
  ): Promise<ArrayBuffer> {
    const caminho = `/v2/recebidos/${encodeURIComponent(chave)}/pdf${this.escopoRecebido(opcoes)}`;
    const resposta = await this.obterBruto(caminho);
    return resposta.arrayBuffer();
  }

  /**
   * `POST /v2/recebidos/{chave}/manifestacao` — ciência, confirmação, desconhecimento ou não realizada (estes
   * dois exigem `justificativa` de 15 a 255). A mesma manifestação repetida não é transmitida de novo.
   */
  manifestarRecebido(
    chave: string,
    pedido: { tipo: ManifestacaoRecebido; justificativa?: string },
    escopo: EscopoRecebido = {},
  ): Promise<{
    chave: string;
    tipo: ManifestacaoRecebido;
    tipo_evento: string;
    descricao: string;
    sequencia: number;
    cstat: string;
    motivo: string | null;
    protocolo: string | null;
    registrada_em: string;
    ja_estava_registrada: boolean;
    documento: Recebido;
  }> {
    const sufixo = this.escopoRecebido(escopo);
    return this.pedir(`/v2/recebidos/${encodeURIComponent(chave)}/manifestacao${sufixo}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/bpe/emitir` — BP-e (modelo 63): confere, numera, gera, assina e transmite; com `contingencia`
   * (dhCont e xJust), gera off-line e não transmite.
   *
   * O corpo é o `BPeEmitirIn` do OpenAPI (tags do leiaute com sufixo `_cents`/`_ppm`). A `Idempotency-Key` (8 a 120
   * caracteres) é obrigatória: repetir a **mesma** chave com o mesmo corpo devolve o mesmo bilhete (`ja_existia:
   * true`) sem reenviar, e a mesma chave com outro corpo é `IDEMPOTENCIA_CONFLITO`. Depois de uma queda
   * (`AUTORIZADOR_INACESSIVEL`), consulte o bilhete antes de repetir. Estado com prova: `POST /v2/bpe/documentos`.
   */
  emitirBpe(pedido: Record<string, unknown>, idempotencyKey: string): Promise<BPeOut> {
    return this.pedir<BPeOut>("/v1/bpe/emitir", {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /**
   * `POST /v1/exportacoes` — pede o ZIP de XML do período (processado pelo worker). Pedido igual já vigente devolve o
   * mesmo pedido. Com a credencial do acesso delegado (contador), só o que a delegação cobre.
   */
  solicitarExportacao(pedido: PedidoExportacao): Promise<Exportacao> {
    return this.pedir<Exportacao>("/v1/exportacoes", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/bpe/{chave}/consultar` — consulta o BP-e no autorizador e completa a prova. */
  consultarBpe(chave: string): Promise<BPeOut> {
    return this.pedir<BPeOut>(`/v1/bpe/${encodeURIComponent(chave)}/consultar`, { method: "POST" });
  }

  /** `POST /v1/bpe/{chave}/eventos` — cancelamento, não embarque, alteração de poltrona, excesso de bagagem,
   * vinculação do pagamento (e o cancelamento dela) ou fornecimento não realizado. */
  eventoBpe(chave: string, tipo: TipoEventoBPe, dados: Record<string, unknown>): Promise<EventoBPeOut> {
    return this.pedir<EventoBPeOut>(`/v1/bpe/${encodeURIComponent(chave)}/eventos`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tipo, dados }),
    });
  }

  /**
   * `POST /v1/bpe-tm/emitir` e `POST /v1/bpe-ta/emitir` — BP-e TM ou TA: confere, numera (a numeração é a do BP-e
   * normal), gera, assina e transmite ao serviço da variante. O corpo é o `PedidoIn` da variante no OpenAPI; a
   * `Idempotency-Key` é obrigatória e se comporta como em `emitirBpe`.
   */
  emitirBpeVariante(
    variante: VarianteBPe,
    pedido: Record<string, unknown>,
    idempotencyKey: string,
  ): Promise<BPeOut> {
    return this.pedir<BPeOut>(`/v1/${variante}/emitir`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": idempotencyKey },
      body: JSON.stringify(pedido),
    });
  }

  /** `POST /v1/bpe-tm/{chave}/consultar` e `POST /v1/bpe-ta/{chave}/consultar`. */
  consultarBpeVariante(variante: VarianteBPe, chave: string): Promise<BPeOut> {
    return this.pedir<BPeOut>(`/v1/${variante}/${encodeURIComponent(chave)}/consultar`, { method: "POST" });
  }

  /** `POST /v1/bpe-tm/{chave}/eventos` e `POST /v1/bpe-ta/{chave}/eventos`: o TM aceita cancelamento e vinculação do
   * pagamento; o TA, cancelamento, não embarque, fornecimento não realizado e vinculação do pagamento. */
  eventoBpeVariante(
    variante: VarianteBPe,
    chave: string,
    tipo: TipoEventoBPe,
    dados: Record<string, unknown>,
  ): Promise<EventoBPeOut> {
    return this.pedir<EventoBPeOut>(`/v1/${variante}/${encodeURIComponent(chave)}/eventos`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tipo, dados }),
    });
  }

  /** `GET /v1/bpe/status` — status do serviço do autorizador do BP-e da UF (BPeStatusServico). */
  statusBpe(uf: string, ambiente: "homologacao" | "producao" = "homologacao"): Promise<Record<string, unknown>> {
    const parametros = new URLSearchParams({ uf, ambiente });
    return this.pedir(`/v1/bpe/status?${parametros.toString()}`);
  }

  /** `GET /v1/exportacoes` — pedidos que esta credencial alcança. */
  exportacoes(limite = 50): Promise<Exportacao[]> {
    return this.pedir<Exportacao[]>(`/v1/exportacoes?limite=${limite}`);
  }

  /** `GET /v1/exportacoes/{id}` — estado, progresso, contagem e arquivo. */
  exportacao(exportacaoId: string): Promise<Exportacao> {
    return this.pedir<Exportacao>(`/v1/exportacoes/${encodeURIComponent(exportacaoId)}`);
  }

  /** `DELETE /v1/exportacoes/{id}` — cancela e apaga a cópia gerada; o XML fiscal não é tocado. */
  cancelarExportacao(exportacaoId: string): Promise<Exportacao> {
    return this.pedir<Exportacao>(`/v1/exportacoes/${encodeURIComponent(exportacaoId)}`, {
      method: "DELETE",
    });
  }

  /**
   * `GET /v1/exportacoes/{id}/arquivo` — o ZIP (XML byte a byte e `manifesto.json` com SHA-256 de cada um). Confira
   * o cabeçalho `X-Arquivo-SHA256`; vencido é 410 `EXPORTACAO_EXPIRADA`.
   */
  async baixarExportacao(exportacaoId: string): Promise<ArrayBuffer> {
    const resposta = await this.obterBruto(
      `/v1/exportacoes/${encodeURIComponent(exportacaoId)}/arquivo`,
    );
    return resposta.arrayBuffer();
  }

  private escopoRecebido(escopo: EscopoRecebido & { formato?: string }): string {
    const parametros = new URLSearchParams(escopo as Record<string, string>);
    return parametros.toString() ? `?${parametros.toString()}` : "";
  }

  private async obterBruto(caminho: string, init: RequestInit = {}): Promise<Response> {
    const resposta = await this.http(`${this.baseUrl}${caminho}`, {
      ...init,
      headers: { ...this.cabecalhos(), ...(init.headers as Record<string, string> | undefined) },
    });
    if (!resposta.ok) {
      const problema = (await resposta.json().catch(() => ({
        status: resposta.status,
        title: resposta.statusText,
        detail: resposta.statusText,
        type: "about:blank",
      }))) as Problema;
      throw new ErroApi(problema);
    }
    return resposta;
  }
}
