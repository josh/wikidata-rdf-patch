import datetime
import itertools
import logging
import re
import urllib.parse
import urllib.request
import uuid
from collections import defaultdict
from collections.abc import Iterable, Iterator
from copy import deepcopy
from dataclasses import dataclass
from typing import TextIO

from rdflib import XSD, Graph
from rdflib.namespace import Namespace, NamespaceManager
from rdflib.term import BNode, Literal, URIRef

from . import mediawiki_api, wikidata_typing
from .rdflib import (
    GraphObject,
    GraphSubject,
    graph_empty_node,
    graph_literal,
    graph_objects,
    graph_predicate_objects,
    graph_predicates,
    graph_subjects,
    graph_urirefs,
    graph_value,
)

logger = logging.getLogger("rdf_patch")

P = Namespace("http://www.wikidata.org/prop/")
PQ = Namespace("http://www.wikidata.org/prop/qualifier/")
PQE = Namespace("http://www.wikidata.org/prop/qualifier/exclusive/")
PQV = Namespace("http://www.wikidata.org/prop/qualifier/value/")
PQVE = Namespace("http://www.wikidata.org/prop/qualifier/value-exclusive/")
PR = Namespace("http://www.wikidata.org/prop/reference/")
PRV = Namespace("http://www.wikidata.org/prop/reference/value/")
PS = Namespace("http://www.wikidata.org/prop/statement/")
PSV = Namespace("http://www.wikidata.org/prop/statement/value/")
PROV = Namespace("http://www.w3.org/ns/prov#")
WD = Namespace("http://www.wikidata.org/entity/")
WDREF = Namespace("http://www.wikidata.org/reference/")
WDS = Namespace("http://www.wikidata.org/entity/statement/")
WDT = Namespace("http://www.wikidata.org/prop/direct/")
WDV = Namespace("http://www.wikidata.org/value/")
WDNO = Namespace("http://www.wikidata.org/prop/novalue/")
RDF = Namespace("http://www.w3.org/1999/02/22-rdf-syntax-ns#")
WIKIBASE = Namespace("http://wikiba.se/ontology#")
RDFS = Namespace("http://www.w3.org/2000/01/rdf-schema#")
SCHEMA = Namespace("http://schema.org/")
GEO = Namespace("http://www.opengis.net/ont/geosparql#")
COMMONS_MEDIA = Namespace("http://commons.wikimedia.org/wiki/Special:FilePath/")

WIKIDATABOTS = Namespace("https://github.com/josh/wikidatabots#")

NS_MANAGER = NamespaceManager(Graph())
NS_MANAGER.bind("wikibase", WIKIBASE)
NS_MANAGER.bind("wd", WD)
NS_MANAGER.bind("wds", WDS)
NS_MANAGER.bind("wdv", WDV)
NS_MANAGER.bind("wdref", WDREF)
NS_MANAGER.bind("wdt", WDT)
NS_MANAGER.bind("p", P)
NS_MANAGER.bind("wdno", WDNO)
NS_MANAGER.bind("ps", PS)
NS_MANAGER.bind("psv", PSV)
NS_MANAGER.bind("pq", PQ)
NS_MANAGER.bind("pqe", PQE)
NS_MANAGER.bind("pqv", PQV)
NS_MANAGER.bind("pqve", PQVE)
NS_MANAGER.bind("pr", PR)
NS_MANAGER.bind("prv", PRV)
NS_MANAGER.bind("geo", GEO)
NS_MANAGER.bind("commonsMedia", COMMONS_MEDIA)
NS_MANAGER.bind("wikidatabots", WIKIDATABOTS)

PREFIXES = """
PREFIX bd: <http://www.bigdata.com/rdf#>
PREFIX cc: <http://creativecommons.org/ns#>
PREFIX dct: <http://purl.org/dc/terms/>
PREFIX geo: <http://www.opengis.net/ont/geosparql#>
PREFIX hint: <http://www.bigdata.com/queryHints#>
PREFIX ontolex: <http://www.w3.org/ns/lemon/ontolex#>
PREFIX owl: <http://www.w3.org/2002/07/owl#>
PREFIX prov: <http://www.w3.org/ns/prov#>
PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX schema: <http://schema.org/>
PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>

PREFIX p: <http://www.wikidata.org/prop/>
PREFIX pq: <http://www.wikidata.org/prop/qualifier/>
PREFIX pqe: <http://www.wikidata.org/prop/qualifier/exclusive/>
PREFIX pqn: <http://www.wikidata.org/prop/qualifier/value-normalized/>
PREFIX pqv: <http://www.wikidata.org/prop/qualifier/value/>
PREFIX pqve: <http://www.wikidata.org/prop/qualifier/value-exclusive/>
PREFIX pr: <http://www.wikidata.org/prop/reference/>
PREFIX prn: <http://www.wikidata.org/prop/reference/value-normalized/>
PREFIX prv: <http://www.wikidata.org/prop/reference/value/>
PREFIX psv: <http://www.wikidata.org/prop/statement/value/>
PREFIX ps: <http://www.wikidata.org/prop/statement/>
PREFIX psn: <http://www.wikidata.org/prop/statement/value-normalized/>
PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdata: <http://www.wikidata.org/wiki/Special:EntityData/>
PREFIX wdno: <http://www.wikidata.org/prop/novalue/>
PREFIX wdref: <http://www.wikidata.org/reference/>
PREFIX wds: <http://www.wikidata.org/entity/statement/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX wdtn: <http://www.wikidata.org/prop/direct-normalized/>
PREFIX wdv: <http://www.wikidata.org/value/>
PREFIX wikibase: <http://wikiba.se/ontology#>

PREFIX wikidatabots: <https://github.com/josh/wikidatabots#>
PREFIX commonsMedia: <http://commons.wikimedia.org/wiki/Special:FilePath/>

"""


PropertyDatatypes = dict[str, wikidata_typing.DataType]


def _format_quantity_decimal(value: Literal) -> str:
    decimal = str(value.toPython())
    return decimal if decimal.startswith("-") else f"+{decimal.removeprefix('+')}"


def _format_datetime_value(value: datetime.datetime, year: int | None = None) -> str:
    return (
        f"+{year if year is not None else value.year:04d}"
        f"-{value.month:02d}-{value.day:02d}"
        f"T{value.hour:02d}:{value.minute:02d}:{value.second:02d}Z"
    )


def _format_time_value(value: Literal) -> str:
    if value.datatype == XSD.date:
        date_value = str(value)
        if date_value.endswith("Z"):
            date_value = date_value[:-1]
        elif (
            len(date_value) >= 6
            and date_value[-6] in "+-"
            and date_value[-3] == ":"
            and date_value[-5:-3].isdigit()
            and date_value[-2:].isdigit()
        ):
            date_value = date_value[:-6]
        return f"+{datetime.date.fromisoformat(date_value):%Y-%m-%dT00:00:00Z}"

    value_python = value.toPython()
    if isinstance(value_python, datetime.datetime):
        value_dt = value_python
    else:
        assert isinstance(value_python, str)
        value_dt = datetime.datetime.fromisoformat(value_python)
    if value_dt.tzinfo is None:
        return _format_datetime_value(value_dt)

    try:
        return _format_datetime_value(value_dt.astimezone(datetime.UTC))
    except OverflowError:
        offset = value_dt.utcoffset()
        assert offset is not None
        if value_dt.year == datetime.MINYEAR and offset > datetime.timedelta():
            normalized = value_dt.replace(year=2, tzinfo=None) - offset
            return _format_datetime_value(normalized, normalized.year - 1)
        if value_dt.year == datetime.MAXYEAR and offset < datetime.timedelta():
            normalized = value_dt.replace(year=9998, tzinfo=None) - offset
            return _format_datetime_value(normalized, normalized.year + 1)
        raise


def _compute_qname(uri: URIRef) -> tuple[str, str]:
    try:
        prefix, _, name = NS_MANAGER.compute_qname(uri, generate=False)
        return (prefix, name)
    except (KeyError, ValueError):
        return ("", str(uri))


def _resolve_object_uriref(
    object: URIRef,
) -> wikidata_typing.WikibaseEntityIdDataValue | wikidata_typing.StringDataValue:
    prefix, local_name = _compute_qname(object)

    if prefix == "wd" and local_name.startswith("Q"):
        return {
            "type": "wikibase-entityid",
            "value": {
                "entity-type": "item",
                "numeric-id": int(local_name[1:]),
                "id": local_name,
            },
        }
    elif prefix == "wd" and local_name.startswith("P"):
        return {
            "type": "wikibase-entityid",
            "value": {
                "entity-type": "property",
                "numeric-id": int(local_name[1:]),
                "id": local_name,
            },
        }
    elif prefix == "commonsMedia":
        return {
            "type": "string",
            "value": urllib.parse.unquote(local_name),
        }
    elif prefix == "":
        return {
            "type": "string",
            "value": local_name,
        }
    else:
        raise NotImplementedError(f"Unknown URI: {prefix}:{local_name} <{object}>")


def _resolve_object_bnode_time_value(
    graph: Graph, object: BNode
) -> wikidata_typing.TimeDataValue:
    if (value := graph_literal(graph, object, WIKIBASE.timeValue)) is not None:
        assert value.datatype is None or value.datatype == XSD.dateTime
    if (precision := graph_literal(graph, object, WIKIBASE.timePrecision)) is not None:
        assert precision.datatype == XSD.integer
        assert 0 <= precision.toPython() <= 14
    if (timezone := graph_literal(graph, object, WIKIBASE.timeTimezone)) is not None:
        assert timezone.datatype == XSD.integer
    if (
        calendar_model := graph_value(graph, object, WIKIBASE.timeCalendarModel)
    ) is not None:
        assert isinstance(calendar_model, URIRef)

    data: wikidata_typing.TimeValue = {
        "time": "",
        "precision": 11,
        "after": 0,
        "before": 0,
        "timezone": 0,
        "calendarmodel": "http://www.wikidata.org/entity/Q1985727",
    }
    if value is not None:
        data["time"] = _format_time_value(value)
    if precision is not None:
        data["precision"] = precision.toPython()
    if timezone is not None:
        data["timezone"] = timezone.toPython()
    if calendar_model is not None:
        data["calendarmodel"] = str(calendar_model)
    assert data["time"] != "", "missing time value"
    return {"type": "time", "value": data}


def _resolve_object_bnode_quantity_value(
    graph: Graph, object: BNode
) -> wikidata_typing.QuantityDataValue:
    if (amount := graph_literal(graph, object, WIKIBASE.quantityAmount)) is not None:
        assert amount.datatype == XSD.decimal
    if (
        upper_bound := graph_literal(graph, object, WIKIBASE.quantityUpperBound)
    ) is not None:
        assert upper_bound.datatype == XSD.decimal
    if (
        lower_bound := graph_literal(graph, object, WIKIBASE.quantityLowerBound)
    ) is not None:
        assert lower_bound.datatype == XSD.decimal
    if (unit := graph_value(graph, object, WIKIBASE.quantityUnit)) is not None:
        assert isinstance(unit, URIRef)

    data: wikidata_typing.QuantityValue = {
        "amount": "",
        "unit": "1",
    }
    if amount is not None:
        data["amount"] = _format_quantity_decimal(amount)
    if upper_bound is not None:
        data["upperBound"] = _format_quantity_decimal(upper_bound)
    if lower_bound is not None:
        data["lowerBound"] = _format_quantity_decimal(lower_bound)
    if unit is not None:
        data["unit"] = "1" if unit == WD.Q199 else str(unit)
    assert data["amount"] != "", "missing amount value"
    return {"type": "quantity", "value": data}


def _resolve_object_bnode(
    graph: Graph, object: BNode, rdf_type: URIRef | None = None
) -> wikidata_typing.QuantityDataValue | wikidata_typing.TimeDataValue:
    bnode_type = rdf_type or graph_value(graph, object, RDF.type)
    if bnode_type == WIKIBASE.TimeValue:
        return _resolve_object_bnode_time_value(graph, object)
    elif bnode_type == WIKIBASE.QuantityValue:
        return _resolve_object_bnode_quantity_value(graph, object)
    else:
        raise NotImplementedError(f"Unknown bnode: {bnode_type}")


def _resolve_object_literal(
    object: Literal,
) -> (
    wikidata_typing.GlobecoordinateDataValue
    | wikidata_typing.MonolingualTextDataValue
    | wikidata_typing.QuantityDataValue
    | wikidata_typing.StringDataValue
    | wikidata_typing.TimeDataValue
):
    if object.language and object.datatype is None:
        return {
            "type": "monolingualtext",
            "value": {
                "language": object.language,
                "text": object.toPython(),
            },
        }

    elif object.datatype == XSD.decimal:
        return {
            "type": "quantity",
            "value": {
                "amount": _format_quantity_decimal(object),
                "unit": "1",
            },
        }
    elif object.language is None and object.datatype is None:
        return {
            "type": "string",
            "value": object.toPython(),
        }
    elif object.datatype == XSD.dateTime or object.datatype == XSD.date:
        return {
            "type": "time",
            "value": {
                "time": _format_time_value(object),
                "precision": 11,
                "after": 0,
                "before": 0,
                "timezone": 0,
                "calendarmodel": "http://www.wikidata.org/entity/Q1985727",
            },
        }
    elif object.datatype == GEO.wktLiteral:
        match = re.match(r"Point\(([-0-9.]+) ([-0-9.]+)\)", object.toPython())
        assert match, f"invalid wktLiteral: {object.toPython()}"
        return {
            "type": "globecoordinate",
            "value": {
                "latitude": float(match.group(2)),
                "longitude": float(match.group(1)),
                "altitude": None,
                "precision": 0.0001,
                "globe": "http://www.wikidata.org/entity/Q2",
            },
        }
    else:
        raise NotImplementedError(f"not implemented datatype: {object.datatype}")


def _resolve_object(graph: Graph, object: GraphObject) -> wikidata_typing.DataValue:
    if isinstance(object, URIRef):
        return _resolve_object_uriref(object)
    elif isinstance(object, BNode):
        return _resolve_object_bnode(graph, object)
    elif isinstance(object, Literal):
        return _resolve_object_literal(object)


def _resolve_snak(
    graph: Graph,
    property_datatypes: PropertyDatatypes,
    pid: str,
    object: GraphObject,
) -> wikidata_typing.Snak:
    assert pid.startswith("P"), pid
    datatype = property_datatypes[pid]
    value = _resolve_object(graph, object)
    assert value["type"] == wikidata_typing.ALLOWED_DATA_TYPE_VALUE_TYPES[datatype]
    snak: wikidata_typing.SnakValue = {
        "snaktype": "value",
        "property": pid,
        "datatype": datatype,
        "datavalue": value,
    }
    return snak


def _resolve_reference_snaks_order(graph: Graph, subject: GraphSubject) -> list[str]:
    snaks_order: list[str] = []

    for predicate in graph_predicates(graph, subject):
        predicate_prefix, predicate_local_name = _compute_qname(predicate)
        if (
            predicate_prefix.startswith("pr")
            and predicate_local_name.startswith("P")
            and predicate_local_name not in snaks_order
        ):
            snaks_order.append(predicate_local_name)

    return snaks_order


def _resolve_object_bnode_reference(
    graph: Graph, property_datatypes: PropertyDatatypes, object: BNode
) -> wikidata_typing.Reference:
    snaks_order = _resolve_reference_snaks_order(graph, object)
    snaks: dict[str, list[wikidata_typing.Snak]] = {}

    for pid in snaks_order:
        if pid not in snaks:
            snaks[pid] = []

        full_objects = list(graph_objects(graph, object, PRV[pid]))
        reference_objects = full_objects or list(graph_objects(graph, object, PR[pid]))
        for reference_object in reference_objects:
            snak = _resolve_snak(graph, property_datatypes, pid, reference_object)
            snaks[pid].append(snak)

    assert len(snaks) > 0
    assert len(snaks_order) > 0

    reference: wikidata_typing.Reference = {
        "snaks": snaks,
        "snaks-order": snaks_order,
    }
    return reference


def _resolve_statement_references(
    graph: Graph, property_datatypes: PropertyDatatypes, subject: GraphSubject
) -> list[wikidata_typing.Reference]:
    references: list[wikidata_typing.Reference] = []
    for prov in graph_objects(graph, subject, PROV.wasDerivedFrom):
        assert isinstance(prov, BNode)
        reference = _resolve_object_bnode_reference(graph, property_datatypes, prov)
        references.append(reference)
    return references


def _resolve_statement_exclusive_references(
    graph: Graph, property_datatypes: PropertyDatatypes, subject: GraphSubject
) -> list[wikidata_typing.Reference]:
    for prov in graph_objects(graph, subject, PROV.wasOnlyDerivedFrom):
        assert isinstance(prov, BNode)
        reference = _resolve_object_bnode_reference(graph, property_datatypes, prov)
        return [reference]
    return []


def _resolve_statement_snak(
    graph: Graph,
    property_datatypes: PropertyDatatypes,
    subject: GraphSubject,
    pid: str,
) -> wikidata_typing.Snak | None:
    if (psv_object := graph_value(graph, subject, PSV[pid])) is not None:
        return _resolve_snak(graph, property_datatypes, pid, psv_object)
    elif (ps_object := graph_value(graph, subject, PS[pid])) is not None:
        return _resolve_snak(graph, property_datatypes, pid, ps_object)
    return None


_RANKS: dict[str, wikidata_typing.Rank] = {
    WIKIBASE.NormalRank: "normal",
    WIKIBASE.DeprecatedRank: "deprecated",
    WIKIBASE.PreferredRank: "preferred",
}


def _resolve_statement_rank(
    graph: Graph, subject: GraphSubject
) -> wikidata_typing.Rank | None:
    if rank_uri := graph_value(graph, subject, WIKIBASE.rank):
        assert isinstance(rank_uri, URIRef)
        return _RANKS[rank_uri]
    return None


def _resolve_statement_qualifiers_order(
    graph: Graph, subject: GraphSubject
) -> list[str]:
    order: list[str] = []
    for predicate in graph_predicates(graph, subject):
        predicate_prefix, predicate_local_name = _compute_qname(predicate)
        if predicate_prefix.startswith("pq") and predicate_local_name not in order:
            order.append(predicate_local_name)
    return order


def _resolve_statement_qualifiers(
    graph: Graph,
    property_datatypes: PropertyDatatypes,
    subject: GraphSubject,
    pid: str,
) -> list[wikidata_typing.Snak]:
    assert pid.startswith("P"), pid
    qualifiers: list[wikidata_typing.Snak] = []

    full_objects = list(graph_objects(graph, subject, PQV[pid]))
    qualifier_objects = full_objects or list(graph_objects(graph, subject, PQ[pid]))
    for qualifier_object in qualifier_objects:
        snak = _resolve_snak(graph, property_datatypes, pid, qualifier_object)
        qualifiers.append(snak)

    if (pqve_object := graph_value(graph, subject, PQE[pid])) is not None:
        snak = _resolve_snak(graph, property_datatypes, pid, pqve_object)
        qualifiers = [snak]

    if (pqve_object := graph_value(graph, subject, PQVE[pid])) is not None:
        snak = _resolve_snak(graph, property_datatypes, pid, pqve_object)
        qualifiers = [snak]

    return qualifiers


def _qid(qid: str) -> str:
    assert qid.startswith("Q"), qid
    return qid


def _pid(pid: str) -> str:
    assert pid.startswith("P"), pid
    return pid


def _new_statement_id(qid: str) -> str:
    assert qid.startswith("Q"), qid
    return f"{qid}${uuid.uuid4()}"


def _item_property_claims(
    item: wikidata_typing.Item, pid: str
) -> list[wikidata_typing.Statement]:
    assert pid.startswith("P"), pid
    if "claims" not in item:
        item["claims"] = {}
    if pid not in item["claims"]:
        item["claims"][pid] = []
    return item["claims"][pid]


def _statement_property_qualifiers(
    statement: wikidata_typing.Statement, pid: str
) -> list[wikidata_typing.Snak]:
    assert pid.startswith("P"), pid
    if "qualifiers" not in statement:
        statement["qualifiers"] = {}
    if "qualifiers-order" not in statement:
        statement["qualifiers-order"] = []
    if pid not in statement["qualifiers"]:
        statement["qualifiers"][pid] = []
    if pid not in statement["qualifiers-order"]:
        statement["qualifiers-order"].append(pid)
    return statement["qualifiers"][pid]


def _delete_statement_property_qualifiers(
    statement: wikidata_typing.Statement, pid: str
) -> None:
    assert pid.startswith("P"), pid
    if "qualifiers" in statement and pid in statement["qualifiers"]:
        del statement["qualifiers"][pid]
    if "qualifiers-order" in statement and pid in statement["qualifiers-order"]:
        statement["qualifiers-order"].remove(pid)


def _statement_references(
    statement: wikidata_typing.Statement,
) -> list[wikidata_typing.Reference]:
    if "references" not in statement:
        statement["references"] = []
    return statement["references"]


def _item_statements(item: wikidata_typing.Item) -> Iterator[wikidata_typing.Statement]:
    for statements in item.get("claims", {}).values():
        yield from statements


def _datavalue_equals(
    a: wikidata_typing.DataValue, b: wikidata_typing.DataValue
) -> bool:
    if a["type"] == "wikibase-entityid" and b["type"] == "wikibase-entityid":
        if a["value"]["entity-type"] != b["value"]["entity-type"]:
            return False
        elif "numeric-id" in a["value"] and "numeric-id" in b["value"]:
            return a["value"]["numeric-id"] == b["value"]["numeric-id"]
        elif "id" in a["value"] and "id" in b["value"]:
            return a["value"]["id"] == b["value"]["id"]
        else:
            return False
    elif a["type"] == "quantity" and b["type"] == "quantity":
        if a["value"].get("unit") != b["value"].get("unit"):
            return False
        if "upperBound" in a["value"] and "upperBound" not in b["value"]:
            return a["value"]["amount"] == b["value"]["amount"]
        else:
            return a == b
    else:
        return a == b


def _snak_equals(a: wikidata_typing.Snak, b: wikidata_typing.Snak) -> bool:
    if a["snaktype"] != b["snaktype"] or a["property"] != b["property"]:
        return False
    elif a["snaktype"] == "value" and b["snaktype"] == "value":
        return _datavalue_equals(a["datavalue"], b["datavalue"])
    else:
        return True


def _any_snak_equals(
    snaks: Iterable[wikidata_typing.Snak], snak: wikidata_typing.Snak
) -> bool:
    return any(_snak_equals(s, snak) for s in snaks)


def _only_snak_equals(
    snaks: Iterable[wikidata_typing.Snak], snak: wikidata_typing.Snak
) -> bool:
    snaks_lst = list(snaks)
    return len(snaks_lst) == 1 and _snak_equals(snaks_lst[0], snak)


def _statements_contains_snak(
    statements: Iterable[wikidata_typing.Statement], snak: wikidata_typing.Snak
) -> bool:
    return any(_snak_equals(statement["mainsnak"], snak) for statement in statements)


def _statements_contains_direct_snak(
    statements: Iterable[wikidata_typing.Statement], snak: wikidata_typing.Snak
) -> bool:
    return any(
        _snak_equals(statement["mainsnak"], snak)
        for statement in statements
        if statement["rank"] != "deprecated"
    )


def _snaks_equals(
    a: Iterable[wikidata_typing.Snak], b: Iterable[wikidata_typing.Snak]
) -> bool:
    a_list = list(a)
    b_list = list(b)
    if len(a_list) != len(b_list):
        return False

    matched_a: list[int | None] = [None] * len(b_list)

    def find_match(a_index: int, seen_b: set[int]) -> bool:
        for b_index, candidate in enumerate(b_list):
            if b_index in seen_b or not _snak_equals(a_list[a_index], candidate):
                continue
            seen_b.add(b_index)
            previous_a = matched_a[b_index]
            if previous_a is None or find_match(previous_a, seen_b):
                matched_a[b_index] = a_index
                return True
        return False

    for a_index in range(len(a_list)):
        if not find_match(a_index, set()):
            return False
    return True


def _reference_equals(
    a: wikidata_typing.Reference, b: wikidata_typing.Reference
) -> bool:
    if a["snaks"].keys() != b["snaks"].keys():
        return False
    for pid in a["snaks"]:
        if not _snaks_equals(a["snaks"][pid], b["snaks"][pid]):
            return False
    return True


def _references_contains(
    a: Iterable[wikidata_typing.Reference], b: wikidata_typing.Reference
) -> bool:
    return any(_reference_equals(r, b) for r in a)


def _find_claim_guid(
    items: dict[str, wikidata_typing.Item], guid: str
) -> tuple[str, wikidata_typing.Statement]:
    qid, hash = guid.split("-", 1)
    guid = f"{qid}${hash}"

    item = items[qid.upper()]

    for statements in item.get("claims", {}).values():
        for statement in statements:
            if guid == statement["id"]:
                return (qid.upper(), statement)

    assert False, f"Can't resolve statement GUID: {guid}"


def _new_statement(
    graph: Graph,
    property_datatypes: PropertyDatatypes,
    qid: str,
    pid: str,
    subject: BNode,
) -> tuple[wikidata_typing.Statement, str]:
    assert qid.startswith("Q"), qid
    assert pid.startswith("P"), pid

    edit_summary: str = ""

    snak = _resolve_statement_snak(graph, property_datatypes, subject, pid)
    assert snak, f"Can't resolve snak for {qid}/{pid}"

    rank = _resolve_statement_rank(graph, subject) or "normal"

    qualifiers_order = _resolve_statement_qualifiers_order(graph, subject)
    qualifiers: dict[str, list[wikidata_typing.Snak]] = {}
    for qualifier_pid in qualifiers_order:
        qualifiers[qualifier_pid] = _resolve_statement_qualifiers(
            graph, property_datatypes, subject, qualifier_pid
        )

    references = _resolve_statement_exclusive_references(
        graph, property_datatypes, subject
    ) or _resolve_statement_references(graph, property_datatypes, subject)

    if edit_summary_literal := graph_literal(graph, subject, WIKIDATABOTS.editSummary):
        edit_summary = edit_summary_literal.toPython()

    statement: wikidata_typing.Statement = {
        "id": _new_statement_id(qid),
        "type": "statement",
        "rank": rank,
        "mainsnak": snak,
    }

    if len(qualifiers_order) > 0:
        statement["qualifiers"] = qualifiers
        statement["qualifiers-order"] = qualifiers_order

    if len(references) > 0:
        statement["references"] = references

    return statement, edit_summary


def _detect_changed_claims(
    original_items: dict[str, wikidata_typing.Item],
    updated_items: dict[str, wikidata_typing.Item],
) -> Iterator[tuple[str, wikidata_typing.Statement]]:
    original_claims_by_guid: dict[str, wikidata_typing.Statement] = {}
    for item in original_items.values():
        for statement in _item_statements(item):
            guid = statement["id"]
            assert guid
            original_claims_by_guid[guid] = statement

    for item in updated_items.values():
        for statement in _item_statements(item):
            guid = statement.get("id", "")
            if (
                not guid
                or guid not in original_claims_by_guid
                or statement != original_claims_by_guid[guid]
            ):
                yield item["id"], statement


def _prefetch_items(
    graph: Graph, user_agent: str, deadline: float = float("inf")
) -> tuple[dict[str, wikidata_typing.Item], set[str]]:
    qids: set[str] = set()

    for uri in graph_urirefs(graph):
        prefix, local_name = _compute_qname(uri)
        if prefix == "wd" and re.match(r"^Q\d+$", local_name):
            qids.add(local_name)
        elif prefix == "wds" and (m := re.match(r"^(Q\d+|q\d+)-", local_name)):
            qids.add(m.group(1))

    if len(qids) == 0:
        logger.debug("No items prefetched")
        return {}, set()

    items: dict[str, wikidata_typing.Item] = {}
    missing_items: set[str] = set()

    for qid_batch in itertools.batched(qids, n=50):
        entities = mediawiki_api.wbgetentities(
            ids=list(qid_batch),
            user_agent=user_agent,
            deadline=deadline,
        )
        for qid, entity in entities.items():
            if "missing" in entity:
                logger.warning("%s missing", qid)
                missing_items.add(qid)
            else:
                assert entity["type"] == "item"
                items[qid] = entity

    logger.debug("Prefetched %d items", len(items))
    return items, missing_items


def _prefetch_property_datatypes(
    graph: Graph,
    user_agent: str,
    deadline: float = float("inf"),
    datatypes: PropertyDatatypes | None = None,
) -> PropertyDatatypes:
    if datatypes is None:
        datatypes = {}
    pids: set[str] = set()
    property_prefixes = {
        "p",
        "pq",
        "pqe",
        "pqv",
        "pqve",
        "pr",
        "prv",
        "ps",
        "psv",
        "wdt",
    }

    for uri in graph_urirefs(graph):
        prefix, local_name = _compute_qname(uri)
        if (
            prefix in property_prefixes
            and re.match(r"^P\d+$", local_name)
            and local_name not in datatypes
        ):
            pids.add(local_name)

    if len(pids) == 0:
        logger.debug("No properties prefetched")
        return datatypes

    for pid_batch in itertools.batched(sorted(pids), n=50):
        entities = mediawiki_api.wbgetentities(
            ids=list(pid_batch),
            user_agent=user_agent,
            deadline=deadline,
        )
        for pid, entity in entities.items():
            assert entity["type"] == "property"
            datatypes[pid] = entity["datatype"]
    logger.debug("Prefetched %d property datatypes", len(pids))
    return datatypes


def _update_statement(
    graph: Graph,
    property_datatypes: PropertyDatatypes,
    qid: str,
    statement_subject: GraphSubject,
    statement: wikidata_typing.Statement,
    edit_summaries: set[str],
) -> None:
    assert qid.startswith("Q"), qid

    if rank := _resolve_statement_rank(graph, statement_subject):
        statement["rank"] = rank

    if (
        snak := _resolve_statement_snak(
            graph,
            property_datatypes,
            statement_subject,
            statement["mainsnak"]["property"],
        )
    ) and not _snak_equals(statement["mainsnak"], snak):
        statement["mainsnak"] = snak

    if new_references := _resolve_statement_references(
        graph, property_datatypes, statement_subject
    ):
        assert len(new_references) > 0
        existing_references = _statement_references(statement)
        for new_reference in new_references:
            if not _references_contains(existing_references, new_reference):
                existing_references.append(new_reference)

    if new_references := _resolve_statement_exclusive_references(
        graph, property_datatypes, statement_subject
    ):
        assert len(new_references) == 1
        existing_references = _statement_references(statement)
        if len(existing_references) != 1 or not _reference_equals(
            existing_references[0], new_references[0]
        ):
            statement["references"] = new_references

    for predicate, object in graph_predicate_objects(graph, statement_subject):
        predicate_prefix, predicate_local_name = _compute_qname(predicate)

        if predicate_prefix == "pq" or predicate_prefix == "pqv":
            pid = _pid(predicate_local_name)
            if predicate_prefix == "pq" and any(
                graph_objects(graph, statement_subject, PQV[pid])
            ):
                continue
            snak = _resolve_snak(graph, property_datatypes, pid, object)
            qualifiers = _statement_property_qualifiers(statement, pid)
            if not _any_snak_equals(qualifiers, snak):
                qualifiers.append(snak)

        elif predicate_prefix == "pqe" or predicate_prefix == "pqve":
            pid = _pid(predicate_local_name)
            if graph_empty_node(graph, object):
                _delete_statement_property_qualifiers(statement, pid)
            else:
                snak = _resolve_snak(graph, property_datatypes, pid, object)
                qualifiers = _statement_property_qualifiers(statement, pid)
                if not _only_snak_equals(qualifiers, snak):
                    qualifiers.clear()
                    qualifiers.append(snak)

    if edit_summary_literal := graph_literal(
        graph, statement_subject, WIKIDATABOTS.editSummary
    ):
        edit_summaries.add(edit_summary_literal.toPython())


def _statement_exists(
    statements: Iterable[wikidata_typing.Statement],
    statement: wikidata_typing.Statement,
) -> bool:
    qualifiers = statement.get("qualifiers", {})
    for existing in statements:
        existing_qualifiers = existing.get("qualifiers", {})
        if (
            existing["rank"] == statement["rank"]
            and _snak_equals(existing["mainsnak"], statement["mainsnak"])
            and existing_qualifiers.keys() == qualifiers.keys()
            and all(
                _snaks_equals(existing_qualifiers[pid], qualifiers[pid])
                for pid in qualifiers
            )
        ):
            return True
    return False


def _update_item(
    graph: Graph,
    property_datatypes: PropertyDatatypes,
    item: wikidata_typing.Item,
    item_subject: GraphSubject,
    edit_summaries: set[str],
) -> None:
    qid = item["id"]

    if edit_summary_literal := graph_literal(
        graph, item_subject, WIKIDATABOTS.editSummary
    ):
        edit_summaries.add(edit_summary_literal.toPython())

    for predicate, object in graph_predicate_objects(graph, item_subject):
        predicate_prefix, predicate_local_name = _compute_qname(predicate)

        if predicate_prefix == "wdt":
            assert isinstance(object, (URIRef, Literal))
            pid = _pid(predicate_local_name)
            snak = _resolve_snak(graph, property_datatypes, pid, object)
            claims = _item_property_claims(item, pid)
            if not _statements_contains_snak(claims, snak):
                statement: wikidata_typing.Statement = {
                    "id": _new_statement_id(qid),
                    "type": "statement",
                    "rank": "normal",
                    "mainsnak": snak,
                }
                claims.append(statement)
            elif not _statements_contains_direct_snak(claims, snak):
                # TODO: Maybe update rank
                logger.warning(
                    "snak for %s/%s %s exists, but is deprecated",
                    qid,
                    pid,
                    object.toPython(),
                )

        elif predicate_prefix == "p":
            assert isinstance(object, BNode)
            pid = _pid(predicate_local_name)
            statement, edit_summary = _new_statement(
                graph=graph,
                property_datatypes=property_datatypes,
                qid=qid,
                pid=pid,
                subject=object,
            )
            claims = _item_property_claims(item, pid)
            if _statement_exists(claims, statement):
                logger.info("statement for %s/%s already exists", qid, pid)
                continue
            claims.append(statement)
            if edit_summary:
                edit_summaries.add(edit_summary)


def process_graph(
    input: TextIO,
    blocked_qids: set[str] | None = None,
    user_agent: str = mediawiki_api.DEFAULT_USER_AGENT,
    deadline: float = float("inf"),
    property_datatypes: PropertyDatatypes | None = None,
) -> Iterator[tuple[str, int, list[wikidata_typing.Statement], str | None]]:
    if blocked_qids is None:
        blocked_qids = set()

    graph = Graph()
    data = PREFIXES + input.read()
    graph.parse(data=data)

    property_datatypes = _prefetch_property_datatypes(
        graph, user_agent, deadline, property_datatypes
    )
    items, missing_items = _prefetch_items(graph, user_agent, deadline)
    original_items = deepcopy(items)

    edit_summaries: dict[str, set[str]] = defaultdict(lambda: set())

    for subject in graph_subjects(graph):
        if isinstance(subject, BNode):
            continue

        assert isinstance(subject, URIRef)
        prefix, local_name = _compute_qname(subject)

        if prefix == "wd":
            assert isinstance(subject, URIRef)
            qid = _qid(local_name)
            if qid in missing_items:
                logger.warning("%s deleted, skipping %s item", qid, subject)
                continue
            _update_item(
                graph=graph,
                property_datatypes=property_datatypes,
                item=items[qid],
                item_subject=subject,
                edit_summaries=edit_summaries[qid],
            )

        elif prefix == "wds":
            assert isinstance(subject, URIRef)
            qid_from_guid = local_name.split("-", 1)[0].upper()
            if qid_from_guid in missing_items:
                logger.warning(
                    "%s deleted, skipping %s statement",
                    qid_from_guid,
                    subject,
                )
                continue
            qid, claim = _find_claim_guid(items, local_name)
            _update_statement(
                graph=graph,
                property_datatypes=property_datatypes,
                qid=qid,
                statement_subject=subject,
                statement=claim,
                edit_summaries=edit_summaries[qid],
            )

    changed_statements: dict[str, list[wikidata_typing.Statement]] = {}
    for qid, statement in _detect_changed_claims(
        original_items=original_items,
        updated_items=items,
    ):
        if qid not in changed_statements:
            changed_statements[qid] = []
        changed_statements[qid].append(statement)

    for qid, statements in changed_statements.items():
        if qid in blocked_qids:
            logger.warning("Skipping edit, %s is blocked", qid)
            continue
        summary: str | None = None
        if summaries := edit_summaries[qid]:
            summary = ", ".join(sorted(summaries))
        assert summary != ""
        assert len(statements) > 0
        lastrevid = items[qid]["lastrevid"]
        yield qid, lastrevid, statements, summary


@dataclass
class NewItem:
    if_none_match: str
    labels: wikidata_typing.Labels
    descriptions: wikidata_typing.Descriptions
    claims: list[wikidata_typing.Statement]
    summary: str | None


def _resolve_terms(
    graph: Graph, subject: BNode, predicate: URIRef
) -> dict[str, wikidata_typing.MultilingualTextValue]:
    terms: dict[str, wikidata_typing.MultilingualTextValue] = {}
    for object in graph_objects(graph, subject, predicate):
        if not isinstance(object, Literal) or not object.language:
            raise ValueError(f"new item needs a language on {object!r}")
        if object.language in terms:
            raise ValueError(f"new item has two {object.language} values: {object!r}")
        terms[object.language] = {
            "language": object.language,
            "value": str(object),
        }
    return terms


def _resolve_if_none_match(graph: Graph, subject: BNode) -> str:
    queries = list(graph_objects(graph, subject, WIKIDATABOTS.ifNoneMatch))
    if len(queries) != 1 or not str(queries[0]).strip():
        raise ValueError("new item needs exactly one wikidatabots:ifNoneMatch query")
    return str(queries[0])


def process_new_items(
    input: TextIO,
    user_agent: str = mediawiki_api.DEFAULT_USER_AGENT,
    deadline: float = float("inf"),
    property_datatypes: PropertyDatatypes | None = None,
) -> Iterator[NewItem]:
    graph = Graph()
    graph.parse(data=PREFIXES + input.read())

    subjects = [
        subject
        for subject in graph_subjects(graph)
        if isinstance(subject, BNode) and (subject, RDF.type, WIKIBASE.Item) in graph
    ]
    if not subjects:
        return

    property_datatypes = _prefetch_property_datatypes(
        graph, user_agent, deadline, property_datatypes
    )

    for subject in subjects:
        if_none_match = _resolve_if_none_match(graph, subject)
        labels = _resolve_terms(graph, subject, RDFS.label)
        if not labels:
            raise ValueError("new item needs an rdfs:label")

        draft: wikidata_typing.Item = {
            "type": "item",
            "title": "",
            "lastrevid": 0,
            "id": "Q0",
        }
        edit_summaries: set[str] = set()
        _update_item(
            graph=graph,
            property_datatypes=property_datatypes,
            item=draft,
            item_subject=subject,
            edit_summaries=edit_summaries,
        )
        claims = list(_item_statements(draft))
        for statement in claims:
            statement.pop("id")

        yield NewItem(
            if_none_match=if_none_match,
            labels=labels,
            descriptions=_resolve_terms(graph, subject, SCHEMA.description),
            claims=claims,
            summary=", ".join(sorted(edit_summaries)) or None,
        )
