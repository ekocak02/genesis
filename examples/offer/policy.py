"""Two independently approved synthetic sales scenarios. No user-directed pricing."""
from decimal import Decimal
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import subprocess
import tomllib

DAY = "2026-12-16"
PRICES = {"valid": "24.00", "low": "21.00"}
COST = "15.00"
DATA = "quote-data.json"
PDF, WORD = "teklif.pdf", "teklif.docx"
TARGETS = (PDF, WORD)
RULES = ("margin", "documents", "transport")
VERSIONS = {"senses": "0.3.0", "cortex": "0.2.0", "hands": "0.1.1", "guardian": "0.1.0"}
SUPPORTED_VERSION_SETS = (
    VERSIONS,
    VERSIONS | {"hands": "0.1.0"},
    VERSIONS | {"cortex": "0.3.0"},
    VERSIONS | {"cortex": "0.3.0", "hands": "0.1.0"},
)


class Stop(Exception):
    def __init__(self, reason, action, state="blocked"):
        self.reason, self.action, self.state = reason, action, state
        super().__init__(reason)


def require(condition, reason, action):
    if not condition:
        raise Stop(reason, action)


def encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def digest(data):
    return sha256(data).hexdigest()


def manifest(files):
    return {key: digest(body) for key, body in files.items()}


def dependencies():
    import genesis_cortex
    import genesis_guardian
    import genesis_hands
    import genesis_senses
    import docx
    import reportlab
    from importlib import metadata

    try:
        hands = metadata.version("genesis-hands")
    except metadata.PackageNotFoundError:
        config = Path(genesis_hands.__file__).resolve().parents[1] / "pyproject.toml"
        hands = tomllib.loads(config.read_text())["project"]["version"]
    versions = dict(cortex=genesis_cortex.__version__, guardian=genesis_guardian.__version__,
                    hands=hands, senses=genesis_senses.__version__)
    require(versions in SUPPORTED_VERSION_SETS,
            "module version mismatch", "Restore the documented packages.")
    return versions | {"python-docx": docx.__version__, "reportlab": reportlab.Version}


def fixtures(job):
    price = PRICES[job]
    number = job.upper() + "-716"
    base = dict(kind="decision", reason="Synthetic price review", text=number + " approval",
                topic=number, scope="shared")
    old = dict(base, id="previous", date="2026-12-01", outcome="USD stand=20.00")
    active = dict(base, id=job, date=DAY, supersedes="previous", outcome="USD stand=" + price)
    fence = chr(96) * 3
    records = "".join(f"{fence}cortex\n{encode(d).decode()}\n{fence}\n\n" for d in (old, active))
    return {"decisions.md": records.encode(),
            "prices.csv": f"job,currency,sale,cost\n{number},USD,{price},{COST}\n".encode()}


def observe(job, sources):
    import genesis_cortex
    import genesis_senses

    number = job.upper() + "-716"
    context = genesis_cortex.run("context", {
        "documents": {"sales": sources["decisions.md"].decode()}, "query": number,
        "today": DAY, "as_of": DAY, "audience": "shared"})
    card, = context["cards"]
    require(context["status"] == "recorded" and not context["warnings"] and
            card["kind"] == "decision" and card["id"] == job and not card["alerts"] and
            [item["id"] for item in card["history"]] == ["previous"] and
            card["outcome"] == "USD stand=" + PRICES[job],
            "approval mismatch", "Request a review of the recorded pricing decision.")
    request = {"source": {"id": job, "path": "prices.csv"}}
    found = genesis_senses.run("discover", request, root=Path.cwd())
    revision = digest(sources["prices.csv"])
    expected_source = {"id": job, "revision": revision}
    error = ("incomplete observation", "Inspect the full CSV and its current generation.")
    require(found["schema"] == "senses.v1" and found["ok"] is True and found["truncated"] is False
            and found["source"] == expected_source and len(found["observations"]) == 1, *error)
    schema = found["observations"][0]
    require(schema["method"] == "csv" and schema["value"]["rows"] == 2 and
            schema["value"]["headers"] == ["job", "currency", "sale", "cost"], *error)
    rows = genesis_senses.run("extract", request | {
        "revision": revision, "generation": found["generation"],
        "selector": {"start_row": 2, "end_row": 2}}, root=Path.cwd())
    require(rows["schema"] == "senses.v1" and rows["ok"] is True and rows["truncated"] is False
            and rows["source"] == expected_source and rows["generation"] == found["generation"]
            and len(rows["observations"]) == 1, *error)
    row = rows["observations"][0]
    require(row["method"] == "csv" and row["location"] == {"row": 2}
            and row["value"] == [number, "USD", PRICES[job], COST], *error)
    quote = dict(quote_number=number, issued_on=DAY, issuer="Example Studio", recipient="Demo Shop",
                 currency="USD", items=[dict(id="stand", name="Stand", quantity=1,
                                             unit_price=row["value"][2])])
    return quote, dict(job=job, cortex=context, discovery=found, extract=rows)


def contract(job, sources):
    return dict(task=job, date=DAY, version=1, authority="local-demo", outputs=list(TARGETS),
                sources=manifest(sources),
                requirements=[dict(id=name, verifier=name, version="1", severity="critical",
                                   required=True, expected=job) for name in RULES])


def result(ok, observed, location, reason):
    return dict(status="PASS" if ok else "FAIL", observed=observed, location=location,
                reason=reason, limitations=["Fixed synthetic single-item offer"])


def margin(rule, files, sources, run_id):
    _, _, sale, cost = sources["prices.csv"].decode().splitlines()[1].split(",")
    ok = (Decimal(sale) - Decimal(cost)) * 100 >= Decimal(sale) * 30
    return result(ok, dict(sale=sale, cost=cost), "prices.csv", "Gross margin must reach 30%.")


def documents(rule, files, sources, run_id):
    from docx import Document

    money = PRICES[rule["expected"]].replace(".", ",")
    number = rule["expected"].upper() + "-716"
    total = money + " USD"
    pdf = subprocess.run(["pdftotext", "-layout", "-", "-"], input=files[PDF],
                         capture_output=True, check=True, timeout=10)
    text = " ".join(pdf.stdout.decode().split())
    word = Document(BytesIO(files[WORD]))
    paragraphs = [p.text for p in word.paragraphs]
    items = [[cell.text for cell in row.cells] for row in word.tables[0].rows]
    line = ["Stand", "1", money, money]
    ok = (all(fragment in text for fragment in [number, DAY, "Example Studio", "Demo Shop",
                                                " ".join(line), total])
          and paragraphs == ["Fiyat Teklifi", f"{number} / {DAY}", "Düzenleyen: Example Studio",
                             "Alıcı: Demo Shop", "Genel toplam: " + total]
          and len(word.tables) == 1 and items[1:] == [line])
    return result(ok, dict(pdf=text, paragraphs=paragraphs, rows=items), "candidate",
                  "Check document identity, item, unit price and total.")


def transport(rule, files, sources, run_id):
    outputs = json.loads(sources["hands.json"])["outputs"]
    return result(manifest(files) == outputs, manifest(files), "transport",
                  "Transfer must preserve both HANDS digests.")


REGISTRY = {(fn.__name__, "1"): fn for fn in (margin, documents, transport)}
