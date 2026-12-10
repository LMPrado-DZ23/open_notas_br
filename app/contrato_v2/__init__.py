"""Contrato v2 (`/v2`): envelope único de emissão para todos os modelos, para qualquer cliente.

Os ids `ONB-NNN` citados no código vêm do primeiro consumidor que pediu o contrato (recorte em
`docs/ENTREGA-DZ23.md`); o recurso é genérico. Esta primeira entrega (P0) dá motor a NF-e (55) e NFC-e (65); os demais modelos
aparecem em `/v2/capacidades` com `motor_v2: false` e respondem `501 MODELO_SEM_MOTOR`.
"""
