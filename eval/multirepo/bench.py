"""Cross-service map benchmark on open-source microservice systems. Uses no AI.

  python eval/multirepo/bench.py CLONES_DIR [--out eval/multirepo/results.json]

CLONES_DIR holds the systems below (shallow clones are enough). For each system: extract every repository's
contracts, join them, and count links, service pairs, calls left unlinked and calls that reach no route.
The accuracy figures in results.md come from checking links by hand against the source.
"""
import argparse
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))
from witness_review import contracts as K  # noqa: E402

SOCKSHOP = ["front-end", "carts", "orders", "catalogue", "payment", "user", "shipping", "queue-master"]
SYSTEMS = {
    "Online Boutique": {"clone": ["GoogleCloudPlatform/microservices-demo"], "repos": ["microservices-demo"],
                        "layout": "one repository, 11 services, 5 languages, gRPC"},
    "Sock Shop": {"clone": ["microservices-demo/" + r for r in SOCKSHOP], "repos": ["sockshop/" + r for r in SOCKSHOP],
                  "layout": "8 separate repositories, Node / Java / Go, HTTP and RabbitMQ"},
    "train-ticket": {"clone": ["FudanSELab/train-ticket"], "repos": ["train-ticket"],
                     "layout": "one repository, 41 Java services, HTTP"},
    "eShop": {"clone": ["dotnet/eShop"], "repos": ["eShop"],
              "layout": "one repository, .NET services, HTTP + gRPC + event bus"},
    "PetClinic": {"clone": ["spring-petclinic/spring-petclinic-microservices"],
                  "repos": ["spring-petclinic-microservices"], "layout": "one repository, Spring Cloud services"},
}


def clone(base):
    for name, s in SYSTEMS.items():
        for slug, rel in zip(s["clone"], s["repos"]):
            d = os.path.join(base, rel)
            if not os.path.isdir(d):
                os.makedirs(os.path.dirname(d), exist_ok=True)
                subprocess.run(["git", "clone", "-q", "--depth", "1", "https://github.com/%s.git" % slug, d], check=True)


def run(base):
    out = {}
    for name, s in SYSTEMS.items():
        t0 = time.time()
        mfs = [K.extract(os.path.join(base, r)) for r in s["repos"]]
        j = K.join(mfs)
        secs = time.time() - t0
        pairs = {(l["src"], l["dst"]) for l in j["links"]}
        kinds = {}
        for l in j["links"]:
            kinds[l["kind"]] = kinds.get(l["kind"], 0) + 1
        heads = [subprocess.run(["git", "-C", os.path.join(base, r), "rev-parse", "--short", "HEAD"],
                                capture_output=True, text=True).stdout.strip() for r in s["repos"]]
        out[name] = {
            "layout": s["layout"], "commits": heads,
            "services": sum(1 for m in mfs for sv in m["services"] if sv["dir"] or len(m["services"]) == 1),
            "provides": sum(len(m["provides"]) for m in mfs), "consumes": sum(len(m["consumes"]) for m in mfs),
            "links": len(j["links"]), "linksByKind": kinds, "servicePairs": len(pairs),
            "serviceLevelOnly": sum(1 for l in j["links"] if l.get("level") == "service"),
            "unlinked": len(j["unlinked"]),
            "problems": [{"file": u["consumer"]["file"], "line": u["consumer"]["line"], "reason": u["reason"]}
                         for u in j["unlinked"] if u.get("mismatch") or u["reason"].startswith("no matching route")],
            "seconds": round(secs, 1),
        }
        print("%-16s %4d links  %3d pairs  %2d unlinked  %.1fs" % (name, len(j["links"]), len(pairs),
                                                                   len(j["unlinked"]), secs))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("base")
    ap.add_argument("--clone", action="store_true", help="clone the systems first")
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "results.json"))
    a = ap.parse_args()
    if a.clone:
        clone(a.base)
    res = run(a.base)
    with open(a.out, "w") as fh:
        json.dump(res, fh, indent=1)


if __name__ == "__main__":
    main()
