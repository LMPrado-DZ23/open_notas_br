import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { DanfseHtmlBuilder, DanfseXmlParser } from '@notaas/danfse-viewer';

const xmlPath = new URL('../fixtures/danfse_oracle.xml', import.meta.url);
const xml = await readFile(xmlPath, 'utf8');
const data = await new DanfseXmlParser().parse(xml);
const html = new DanfseHtmlBuilder().build(data);

const expected = {
  numero: '152',
  prestador: 'BARBEARIA CENTRO LTDA',
  tomador: 'CLIENTE EXEMPLO DA SILVA',
  servico: 'Corte de cabelo masculino',
  valorBruto: '85,00',
  valorLiquido: '83,72',
};

assert.equal(data.nNFSe, expected.numero);
assert.equal(data.prestador.xNome, expected.prestador);
assert.equal(data.tomador?.xNome, expected.tomador);
assert.equal(data.xDescServ, expected.servico);
for (const [field, value] of Object.entries(expected)) {
  assert.ok(html.includes(value), `DANFSe do oráculo não contém ${field}: ${value}`);
}
assert.ok(html.length > 10_000, 'HTML do DANFSe do oráculo está inesperadamente vazio');
console.log('DANFSe oracle: parser e HTML renderizam os campos fiscais esperados.');
