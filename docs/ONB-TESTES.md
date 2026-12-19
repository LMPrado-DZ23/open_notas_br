# Requisitos ONB do DZ23 e os testes que os citam

> Gerado por `python -m scripts.gerar_mapa_onb`. Não editar à mão: o `--check` reprova id atendido sem teste,
> citação de id inexistente e esta página desatualizada.

81 requisitos: 22 atendidos, 33 parciais, 21 faltando, 4 em construção e 1 externos.
45 ids citados por algum teste.

## Mapa

| ONB | Estado | Testes que citam | Observação ou o que falta |
|---|---|---|---|
| ONB-001 | parcial | `tests/test_gerar_integracao_v2.py` | `docs/integrations/dz23.md` e `docs/ENTREGA-DZ23.md` continuam escritos à mão, sem gate |
| ONB-002 | atendido | `tests/test_cliente_python_v2.py`<br>`tests/test_contrato_v2.py` | — |
| ONB-003 | parcial | `tests/test_contrato_v2_nfse.py::test_onb_020_031_032_emite_com_prova_xml_e_danfse`<br>`tests/test_contrato_v2_transportes.py::test_onb_020_030_031_032_emite_com_prova_e_le_de_volta` | `/v2/capacidades` sem `uf`, `municipio` e `data`; NFS-e, CT-e e MDF-e respondem 501 |
| ONB-010 | atendido | `tests/test_contrato_v2.py` | NF-e e NFC-e |
| ONB-011 | atendido | `tests/test_contrato_v2_pedido.py` | NF-e e NFC-e |
| ONB-012 | atendido | `tests/test_contrato_v2_pedido.py::test_conversao_de_unidades_sem_float` | NF-e e NFC-e |
| ONB-013 | atendido | `tests/test_contrato_v2_pedido.py`<br>`tests/test_contrato_v2_pedido.py::test_valor_do_icms_diferente_de_base_vezes_aliquota`<br>`tests/test_contrato_v2_regras.py`<br>`tests/test_nf3e_gerador.py`<br>`tests/test_nfcom_pedido.py` | NF-e e NFC-e |
| ONB-014 | falta | — | é da NFS-e, que não tem motor no `/v2` |
| ONB-015 | atendido | `tests/test_contrato_v2.py::test_emissao_em_simulacao_autoriza_com_prova_completa`<br>`tests/test_contrato_v2_pedido.py` | NF-e e NFC-e |
| ONB-020 | atendido | `tests/test_contrato_v2.py` | NF-e e NFC-e |
| ONB-021 | atendido | `tests/test_contrato_v2.py::test_sem_resposta_vira_situacao_incerta_e_reconsulta_resolve`<br>`tests/test_contrato_v2.py::test_tentativa_nova_de_rejeitado_usa_substitui_referencia`<br>`tests/test_contrato_v2_nfse.py::test_onb_021_repeticao_conflito_e_simultaneas`<br>`tests/test_contrato_v2_transportes.py::test_onb_021_duas_requisicoes_simultaneas_enviam_uma_vez`<br>`tests/test_contrato_v2_transportes.py::test_onb_021_nao_consta_so_vale_depois_que_a_emissao_terminou`<br>`tests/test_contrato_v2_transportes.py::test_onb_021_repeticao_devolve_o_mesmo_e_outro_corpo_e_conflito`<br>`tests/test_contrato_v2_transportes.py::test_onb_022_033_rejeicao_e_estado_e_a_nova_tentativa_reusa_o_numero` | NF-e e NFC-e |
| ONB-022 | atendido | `tests/test_contrato_v2_numeracao.py`<br>`tests/test_contrato_v2_operacoes.py`<br>`tests/test_contrato_v2_transportes.py::test_onb_030_soap_fault_nao_saiu_e_o_numero_volta` | NF-e e NFC-e |
| ONB-023 | atendido | `tests/test_contrato_v2_numeracao.py`<br>`tests/test_contrato_v2_transportes.py::test_onb_023_numero_e_chave_sao_do_servico` | NF-e e NFC-e |
| ONB-030 | parcial | `tests/test_bpe_v2.py::TestSemRespostaEReconsulta::test_reconsulta_102_nao_da_o_bilhete_substituido_por_autorizado`<br>`tests/test_contrato_v2_transportes.py::test_onb_022_030_duplicidade_e_incerta_e_o_539_prende_o_numero`<br>`tests/test_contrato_v2_transportes.py::test_onb_030_timeout_e_incerto_e_a_reconsulta_acha_a_prova` | `em_contingencia`, `cancelamento_pendente` e `encerrado` nunca são gravados |
| ONB-031 | atendido | `tests/test_contrato_v2.py::test_protocolo_sem_tpamb_nao_vira_autorizado`<br>`tests/test_contrato_v2_pedido.py`<br>`tests/test_contrato_v2_reconsulta.py`<br>`tests/test_contrato_v2_transportes.py::test_onb_031_prova_incompleta_no_gravado_e_incerta`<br>`tests/test_respostas_repeticao.py` | modelos 55 e 65 |
| ONB-032 | atendido | `tests/test_contrato_v2.py::test_emissao_em_simulacao_autoriza_com_prova_completa` | modelos 55 e 65 |
| ONB-033 | atendido | `tests/test_contrato_v2.py::test_rejeicao_e_denegacao_sao_estado_nao_erro_http` | modelos 55 e 65 |
| ONB-040 | parcial | `tests/test_contrato_v2.py`<br>`tests/test_contrato_v2_nfse.py::test_onb_040_122_cancelamento_com_xml_por_rota`<br>`tests/test_contrato_v2_reconsulta.py`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_041_052_eventos_com_prova_xml_e_linha_do_tempo`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_conflito_tipo_inexistente_e_dados_invalidos`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_evento_rejeitado_e_a_recusa_aparece_na_lista` | sem estado `processando` no evento |
| ONB-041 | parcial | — | faltam os eventos dos outros modelos |
| ONB-042 | parcial | `tests/test_contrato_v2_operacoes.py`<br>`tests/test_contrato_v2_operacoes.py::test_inutilizacao_de_modelo_sem_motor_ou_sem_o_servico`<br>`tests/test_contrato_v2_transportes.py::test_onb_042_operacao_que_o_modelo_nao_tem_e_409` | inutilização no `/v2` sem a data da NT 2023.002 |
| ONB-043 | falta | `tests/test_contingencia_cte.py`<br>`tests/test_contingencia_cte.py::test_onb_043_contingencia_do_cte_pelo_v2`<br>`tests/test_contrato_v2_operacoes.py`<br>`tests/test_contrato_v2_transportes.py::test_onb_043_142_173_offline_fica_em_contingencia_ate_a_regularizacao` | contingência só no `/v1`; `contingencia_transmitida: False` fixo no `/v2` |
| ONB-050 | parcial | `tests/test_contrato_v2.py::test_xml_do_documento_tem_os_tributos_exatamente_como_vieram` | estados de contingência e `encerrado` não existem |
| ONB-051 | parcial | `tests/test_contrato_v2_pdf.py`<br>`tests/test_nf3e_contrato_v2.py::TestLeitura::test_onb_050_xml_so_com_prova` | estados de contingência e `encerrado` não existem |
| ONB-052 | parcial | — | estados de contingência e `encerrado` não existem |
| ONB-060 | parcial | `tests/test_bpe_v2.py::TestEmissaoComProva::test_onb_190_onb_031_simulacao_autoriza_com_prova_de_15_digitos`<br>`tests/test_contrato_v2.py`<br>`tests/test_contrato_v2_avisos.py`<br>`tests/test_contrato_v2_transportes.py::test_onb_040_cancelamento_com_prova_cancela_o_documento`<br>`tests/test_dce_v2.py::TestEmissaoComProva::test_onb_190_onb_031_simulacao_autoriza_com_prova_de_16_digitos`<br>`tests/test_nfcom_v2.py::TestEmissaoComProva::test_onb_190_onb_031_simulacao_autoriza_com_prova_de_16_digitos`<br>`tests/test_webhook_rotacao.py` | faltam os avisos `contingencia.entrou` e `contingencia.saiu` |
| ONB-070 | parcial | `tests/test_contrato_v2.py`<br>`tests/test_contrato_v2_transportes.py::test_onb_070_simulacao_sem_rede_com_marca_e_eventos`<br>`tests/test_seguranca_bola.py` | produção no `/v2` responde 409 `CAPACIDADE_INDISPONIVEL` |
| ONB-071 | atendido | `tests/test_seguranca_bola.py::TestAtaque::test_outro_tenant_recebe_o_mesmo_que_recurso_inexistente` | — |
| ONB-072 | atendido | `tests/test_contrato_v2.py::test_cnpj_base_do_certificado_diferente_do_emitente` | — |
| ONB-073 | parcial | `tests/test_contrato_v2_credenciais.py`<br>`tests/test_nfce_qrcode_csc_rota.py`<br>`tests/test_redacao_de_segredo.py` | o CSC nunca é usado; não há RNTRC no cofre |
| ONB-074 | atendido | `tests/test_contrato_v2_credenciais.py`<br>`tests/test_contrato_v2_nfse.py` | — |
| ONB-080 | parcial | `tests/test_nfce_qrcode_csc_rota.py` | faltam `LEIAUTE_INDISPONIVEL_NA_DATA`, `CSC_AUSENTE`, `RNTRC_AUSENTE`, `MUNICIPIO_SEM_DRIVER` |
| ONB-090 | parcial | — | não há `?data=` |
| ONB-091 | parcial | — | o pacote declarado é `PL_010h` |
| ONB-100 | parcial | `tests/test_contrato_v2_conteudo_rota.py` | goldens do conteúdo pronto; falta remessa |
| ONB-101 | parcial | — | goldens do conteúdo pronto; falta remessa |
| ONB-102 | parcial | `tests/test_contrato_v2_conteudo_rota.py` | goldens do conteúdo pronto; falta remessa |
| ONB-103 | parcial | — | goldens do conteúdo pronto; falta remessa |
| ONB-104 | parcial | — | EPEC e SVC pelo `/v2` faltam |
| ONB-105 | falta | — | CNPJ alfanumérico em emitente, destinatário, chave, DV e certificado |
| ONB-106 | externo | `tests/test_nfce_eventos_endpoints_rotas.py`<br>`tests/test_nfcom_cnpj_alfa.py::test_v2_recusa_na_vespera_e_fecha_o_ciclo_na_implantacao`<br>`tests/test_producao_trava.py`<br>`tests/test_producao_trava.py::test_v2_so_aceita_producao_com_trava_nos_eventos` | D2 |
| ONB-110 | parcial | `tests/test_contrato_v2_conteudo_rota.py` | — |
| ONB-111 | atendido | `tests/test_contrato_v2.py::test_cancelamento_de_nfce` | — |
| ONB-112 | falta | — | contingência da NFC-e pelo `/v2` |
| ONB-113 | falta | — | emitente CPF |
| ONB-114 | falta | — | data da NT na Capability API |
| ONB-120 | falta | `tests/test_contrato_v2_nfse.py` | sem motor no `/v2` |
| ONB-121 | falta | — | sem motor no `/v2` |
| ONB-122 | falta | — | sem motor no `/v2` |
| ONB-123 | falta | — | sem motor no `/v2` |
| ONB-124 | falta | — | sem motor no `/v2` |
| ONB-125 | falta | — | sem motor no `/v2` |
| ONB-126 | falta | — | sem motor no `/v2` |
| ONB-130 | falta | — | — |
| ONB-131 | falta | — | — |
| ONB-132 | falta | — | — |
| ONB-133 | falta | — | — |
| ONB-140 | parcial | `tests/test_contrato_v2_transportes.py`<br>`tests/test_contrato_v2_transportes.py::test_onb_020_030_031_032_emite_com_prova_e_le_de_volta` | só no `/v1`, com ICMS fixo no gerador do CT-e |
| ONB-141 | parcial | `tests/test_contrato_v2_transportes.py::test_onb_021_repeticao_devolve_o_mesmo_e_outro_corpo_e_conflito` | só no `/v1` |
| ONB-142 | falta | `tests/test_contrato_v2_transportes.py::test_onb_142_eventos_da_prestacao_do_cte` | comprovante de entrega 110180/181 e multimodal 110160 |
| ONB-143 | parcial | — | só no `/v1` |
| ONB-144 | falta | — | — |
| ONB-150 | parcial | — | só no `/v1` |
| ONB-151 | falta | — | GTV 110170 |
| ONB-160 | falta | — | CT-e Simplificado |
| ONB-170 | parcial | — | só no `/v1` |
| ONB-171 | parcial | `tests/test_mdfe_evento_rotas.py` | falta o 110116 |
| ONB-172 | parcial | — | só no `/v1` |
| ONB-173 | parcial | — | falta o MDF-e com CT-e Simplificado |
| ONB-174 | parcial | — | só no `/v1` |
| ONB-180 | em_construcao | — | DC-e |
| ONB-181 | em_construcao | — | DC-e |
| ONB-190 | parcial | `tests/test_bpe_variantes_v2.py` | NFCom não integrada |
| ONB-191 | parcial | `tests/test_nfcom_eventos_fisco.py` | eventos do Fisco 2401xx |
| ONB-200 | em_construcao | — | NFAg |
| ONB-201 | em_construcao | — | NFGás |
| ONB-210 | atendido | `tests/test_contrato_v2.py::test_capacidades_lista_todos_os_modelos_e_quem_tem_motor` | — |
| ONB-220 | atendido | `tests/test_recebidos_rotas.py::TestListagem::test_cursor_filtros_e_isolamento` | sem a NFS-e tomada |
| ONB-221 | atendido | `tests/test_recebidos_rotas.py::TestEsperaSobreviveAoReinicio::test_656_barra_tambem_o_consnsu` | — |
| ONB-222 | atendido | `tests/test_recebidos_rotas.py::TestManifestacao::test_conclusivas_com_justificativa_e_ultima_vale` | — |
| ONB-223 | parcial | — | sem a NFS-e tomada pelo ADN |
| ONB-224 | atendido | `tests/test_recebidos_rotas.py::TestCaminhoInteiro::test_resumo_ciencia_completo_xml_pdf_e_espera` | — |

## Não atendidos

- ONB-001 (parcial): `docs/integrations/dz23.md` e `docs/ENTREGA-DZ23.md` continuam escritos à mão, sem gate
- ONB-003 (parcial): `/v2/capacidades` sem `uf`, `municipio` e `data`; NFS-e, CT-e e MDF-e respondem 501
- ONB-014 (falta): é da NFS-e, que não tem motor no `/v2`
- ONB-030 (parcial): `em_contingencia`, `cancelamento_pendente` e `encerrado` nunca são gravados
- ONB-040 (parcial): sem estado `processando` no evento
- ONB-041 (parcial): faltam os eventos dos outros modelos
- ONB-042 (parcial): inutilização no `/v2` sem a data da NT 2023.002
- ONB-043 (falta): contingência só no `/v1`; `contingencia_transmitida: False` fixo no `/v2`
- ONB-050 (parcial): estados de contingência e `encerrado` não existem
- ONB-051 (parcial): estados de contingência e `encerrado` não existem
- ONB-052 (parcial): estados de contingência e `encerrado` não existem
- ONB-060 (parcial): faltam os avisos `contingencia.entrou` e `contingencia.saiu`
- ONB-070 (parcial): produção no `/v2` responde 409 `CAPACIDADE_INDISPONIVEL`
- ONB-073 (parcial): o CSC nunca é usado; não há RNTRC no cofre
- ONB-080 (parcial): faltam `LEIAUTE_INDISPONIVEL_NA_DATA`, `CSC_AUSENTE`, `RNTRC_AUSENTE`, `MUNICIPIO_SEM_DRIVER`
- ONB-090 (parcial): não há `?data=`
- ONB-091 (parcial): o pacote declarado é `PL_010h`
- ONB-100 (parcial): goldens do conteúdo pronto; falta remessa
- ONB-101 (parcial): goldens do conteúdo pronto; falta remessa
- ONB-102 (parcial): goldens do conteúdo pronto; falta remessa
- ONB-103 (parcial): goldens do conteúdo pronto; falta remessa
- ONB-104 (parcial): EPEC e SVC pelo `/v2` faltam
- ONB-105 (falta): CNPJ alfanumérico em emitente, destinatário, chave, DV e certificado
- ONB-106 (externo): D2
- ONB-110 (parcial)
- ONB-112 (falta): contingência da NFC-e pelo `/v2`
- ONB-113 (falta): emitente CPF
- ONB-114 (falta): data da NT na Capability API
- ONB-120 (falta): sem motor no `/v2`
- ONB-121 (falta): sem motor no `/v2`
- ONB-122 (falta): sem motor no `/v2`
- ONB-123 (falta): sem motor no `/v2`
- ONB-124 (falta): sem motor no `/v2`
- ONB-125 (falta): sem motor no `/v2`
- ONB-126 (falta): sem motor no `/v2`
- ONB-130 (falta)
- ONB-131 (falta)
- ONB-132 (falta)
- ONB-133 (falta)
- ONB-140 (parcial): só no `/v1`, com ICMS fixo no gerador do CT-e
- ONB-141 (parcial): só no `/v1`
- ONB-142 (falta): comprovante de entrega 110180/181 e multimodal 110160
- ONB-143 (parcial): só no `/v1`
- ONB-144 (falta)
- ONB-150 (parcial): só no `/v1`
- ONB-151 (falta): GTV 110170
- ONB-160 (falta): CT-e Simplificado
- ONB-170 (parcial): só no `/v1`
- ONB-171 (parcial): falta o 110116
- ONB-172 (parcial): só no `/v1`
- ONB-173 (parcial): falta o MDF-e com CT-e Simplificado
- ONB-174 (parcial): só no `/v1`
- ONB-180 (em_construcao): DC-e
- ONB-181 (em_construcao): DC-e
- ONB-190 (parcial): NFCom não integrada
- ONB-191 (parcial): eventos do Fisco 2401xx
- ONB-200 (em_construcao): NFAg
- ONB-201 (em_construcao): NFGás
- ONB-223 (parcial): sem a NFS-e tomada pelo ADN
