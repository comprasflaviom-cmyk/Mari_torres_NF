"""
Eventos da NFS-e já emitida: cancelamento (e101101) e os motivos da substituição.

Leiaute conferido contra os esquemas oficiais v1.01 (pedRegEvento_v1.01.xsd e
tiposEventos_v1.01.xsd — cópias em tests/xsd/ validam o XML nos testes):

    <pedRegEvento versao="1.01" xmlns="http://www.sped.fazenda.gov.br/nfse">
      <infPedReg Id="PRE{chave(50)}{tipo do evento(6)}">
        tpAmb, verAplic, dhEvento, CNPJAutor, chNFSe,
        <e101101> xDesc ("Cancelamento de NFS-e"), cMotivo, xMotivo </e101101>
      </infPedReg>
      <Signature/>          ← assinatura do infPedReg, igual à da DPS
    </pedRegEvento>

Enviado em POST /nfse/{chave}/eventos, campo `pedidoRegistroEventoXmlGZipB64`.

Corrigir uma nota não é um evento que o app manda: é uma DPS nova com o grupo
<subst> (chave da nota errada + motivo). Autorizada a nova, a própria Receita
registra na antiga o "Cancelamento por Substituição" (e105102).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone, timedelta
from xml.etree import ElementTree as ET

from .config import NAMESPACE_DPS, VERSAO_APLICATIVO

VERSAO_EVENTOS = "1.01"
EVENTO_CANCELAMENTO = "101101"

MOTIVOS_CANCELAMENTO = {
    "1": "Erro na emissão",
    "2": "Serviço não prestado",
    "9": "Outros",
}

# Motivos aceitos no grupo <subst> da DPS (TSCodJustSubst).
MOTIVOS_SUBSTITUICAO = {
    "99": "Outros (correção de dados da nota)",
    "01": "Desenquadramento do Simples Nacional",
    "02": "Enquadramento no Simples Nacional",
    "03": "Inclusão retroativa de imunidade/isenção",
    "04": "Exclusão retroativa de imunidade/isenção",
    "05": "Rejeição da nota pelo tomador",
}

_CHAVE = re.compile(r"[0-9]{8}(1[0-9]{14}|2[0-9A-Z]{14})[0-9]{27}")
BRASILIA = timezone(timedelta(hours=-3))


class ErroEvento(ValueError):
    """Dado inválido para montar o evento — mensagem pronta para a tela."""


def validar_justificativa(texto: str) -> str:
    """15 a 255 caracteres, numa linha só (o esquema recusa quebra de linha)."""
    limpo = " ".join((texto or "").split())
    if len(limpo) < 15:
        raise ErroEvento("Escreva o motivo com pelo menos 15 letras (ex.: \"Valor digitado errado\").")
    if len(limpo) > 255:
        raise ErroEvento("O motivo pode ter no máximo 255 letras.")
    return limpo


def validar_chave(chave: str) -> str:
    if not _CHAVE.fullmatch(chave or ""):
        raise ErroEvento("Chave de acesso da nota inválida.")
    return chave


def montar_pedido_cancelamento(
    chave: str,
    cnpj_autor: str,
    tp_amb: int,
    motivo: str,
    justificativa: str,
    agora: datetime | None = None,
) -> bytes:
    """XML (ainda sem assinatura) do pedido de cancelamento da NFS-e."""
    validar_chave(chave)
    if motivo not in MOTIVOS_CANCELAMENTO:
        raise ErroEvento("Escolha o motivo do cancelamento.")
    justificativa = validar_justificativa(justificativa)
    agora = (agora or datetime.now(BRASILIA)).astimezone(BRASILIA).replace(microsecond=0)

    ns = f"{{{NAMESPACE_DPS}}}"
    ET.register_namespace("", NAMESPACE_DPS)
    raiz = ET.Element(f"{ns}pedRegEvento", {"versao": VERSAO_EVENTOS})
    inf = ET.SubElement(raiz, f"{ns}infPedReg", {"Id": f"PRE{chave}{EVENTO_CANCELAMENTO}"})
    for nome, valor in (
        ("tpAmb", str(tp_amb)),
        ("verAplic", VERSAO_APLICATIVO),
        ("dhEvento", agora.isoformat()),
        ("CNPJAutor", re.sub(r"\D", "", cnpj_autor)),
        ("chNFSe", chave),
    ):
        ET.SubElement(inf, f"{ns}{nome}").text = valor
    grupo = ET.SubElement(inf, f"{ns}e{EVENTO_CANCELAMENTO}")
    ET.SubElement(grupo, f"{ns}xDesc").text = "Cancelamento de NFS-e"
    ET.SubElement(grupo, f"{ns}cMotivo").text = motivo
    ET.SubElement(grupo, f"{ns}xMotivo").text = justificativa
    return ET.tostring(raiz, encoding="utf-8", xml_declaration=True)


def dados_para_correcao(xml_nfse: bytes) -> dict:
    """Os dados da nota original, crus, para pré-preencher a nota corrigida."""
    from lxml import etree

    raiz = etree.fromstring(xml_nfse)

    def campo(caminho: str) -> str:
        partes = "/".join(f"*[local-name()='{p}']" for p in caminho.split("/"))
        achados = raiz.xpath(f"//{partes}")
        return (achados[0].text or "").strip() if achados else ""

    return {
        "n_nfse": campo("infNFSe/nNFSe"),
        "competencia": campo("infDPS/dCompet")[:7],
        "valor": campo("valores/vServPrest/vServ"),
        "descricao": campo("serv/cServ/xDescServ"),
        "ctribnac": campo("serv/cServ/cTribNac"),
        "ctribmun": campo("serv/cServ/cTribMun"),
        "tomador": {
            "documento": campo("toma/CNPJ") or campo("toma/CPF"),
            "razao_social": campo("toma/xNome"),
            "email": campo("toma/email"),
            "telefone": campo("toma/fone"),
            "logradouro": campo("toma/end/xLgr"),
            "numero": campo("toma/end/nro"),
            "complemento": campo("toma/end/xCpl"),
            "bairro": campo("toma/end/xBairro"),
            "cod_municipio": campo("toma/end/endNac/cMun"),
            "cep": campo("toma/end/endNac/CEP"),
            "uf": "",
        },
    }
