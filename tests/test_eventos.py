"""Cancelamento (evento e101101) e correção (DPS com <subst>) de nota já emitida."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from lxml import etree

from nfse.assinatura import assinar_evento
from nfse.config import NAMESPACE_DPS
from nfse.dps import dps_para_xml, montar_dps
from nfse.eventos import (
    BRASILIA, ErroEvento, dados_para_correcao, montar_pedido_cancelamento, validar_justificativa,
)
from tests.conftest import CHAVE_EXEMPLO, montar_nfse_xml

XSD = Path(__file__).parent / "xsd" / "nfse_v1_01" / "pedRegEvento_v1.01.xsd"
NS = {"n": NAMESPACE_DPS}


def _pedido(**extra) -> bytes:
    dados = dict(chave=CHAVE_EXEMPLO, cnpj_autor="11.222.333/0001-81", tp_amb=2, motivo="1",
                 justificativa="Nota emitida em duplicidade",
                 agora=datetime(2026, 12, 3, 10, 30, tzinfo=BRASILIA))
    dados.update(extra)
    return montar_pedido_cancelamento(**dados)


def test_pedido_de_cancelamento_assinado_passa_no_esquema_oficial(certificado_teste):
    assinado = assinar_evento(_pedido(), certificado_teste)
    raiz = etree.fromstring(assinado)
    esquema = etree.XMLSchema(etree.parse(str(XSD)))
    assert esquema.validate(raiz), esquema.error_log

    inf = raiz.find("n:infPedReg", NS)
    assert inf.get("Id") == f"PRE{CHAVE_EXEMPLO}101101"
    assert raiz.get("versao") == "1.01"
    assert inf.findtext("n:CNPJAutor", namespaces=NS) == "11222333000181"
    assert inf.findtext("n:dhEvento", namespaces=NS) == "2026-12-03T10:30:00-03:00"
    assert inf.findtext("n:e101101/n:xDesc", namespaces=NS) == "Cancelamento de NFS-e"
    referencia = raiz.find("{http://www.w3.org/2000/09/xmldsig#}Signature//"
                           "{http://www.w3.org/2000/09/xmldsig#}Reference")
    assert referencia.get("URI") == f"#PRE{CHAVE_EXEMPLO}101101"


def test_justificativa_curta_longa_ou_com_quebra_de_linha():
    with pytest.raises(ErroEvento, match="15 letras"):
        validar_justificativa("errado")
    with pytest.raises(ErroEvento, match="255"):
        validar_justificativa("x" * 256)
    assert validar_justificativa("Valor\n  digitado   errado") == "Valor digitado errado"


def test_motivo_e_chave_invalidos():
    with pytest.raises(ErroEvento, match="motivo"):
        _pedido(motivo="5")
    with pytest.raises(ErroEvento, match="Chave"):
        _pedido(chave="123")


def test_nota_corrigida_leva_o_grupo_subst_antes_do_prestador(config, linha):
    from dataclasses import replace

    linha = replace(linha, substituicao={"chave": CHAVE_EXEMPLO, "motivo": "99",
                                         "justificativa": "Valor digitado errado na nota"})
    raiz = etree.fromstring(dps_para_xml(montar_dps(config, linha, 2, competencia=date(2026, 10, 1))))
    inf = raiz.find("n:infDPS", NS)
    nomes = [etree.QName(f).localname for f in inf]
    assert nomes.index("subst") == nomes.index("cLocEmi") + 1
    assert nomes.index("subst") + 1 == nomes.index("prest")
    assert [etree.QName(f).localname for f in inf.find("n:subst", NS)] == ["chSubstda", "cMotivo", "xMotivo"]
    assert inf.findtext("n:subst/n:chSubstda", namespaces=NS) == CHAVE_EXEMPLO


def test_nota_normal_nao_tem_subst(config, linha):
    raiz = etree.fromstring(dps_para_xml(montar_dps(config, linha, 1)))
    assert raiz.find("n:infDPS/n:subst", NS) is None


def test_dados_da_nota_original_para_a_correcao(config, linha):
    dados = dados_para_correcao(montar_nfse_xml(config, linha))
    assert dados["n_nfse"] == "84"
    assert dados["competencia"] == "2026-10"
    assert Decimal(dados["valor"]) == linha.valor_servico
    assert dados["descricao"] == linha.descricao
    assert dados["tomador"]["documento"] == linha.documento_tomador
    assert dados["tomador"]["razao_social"] == linha.razao_social
