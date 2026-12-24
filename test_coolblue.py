"""Test zonder internet: python3 -m unittest test_coolblue"""
import json
import unittest
from unittest import mock

import coolblue as c


def product(pid, prijs, voorraad):
    return {"productID": pid, "name": f"PS5 {pid}", "url": f"https://x/{pid}",
            "offers": {"price": prijs, "availability": f"https://schema.org/{voorraad}"}}


def pagina(*producten, extra=""):
    ld = json.dumps({"@type": "ItemList", "itemListElement": list(producten)})
    return f'<html><script type="application/ld+json">{ld}</script>{extra}</html>'


def tweedekans(pid, prijs):
    return (f'<a href="/nl/product-tweedekans/{pid}" rel="nofollow">Voordelige Tweedekans<div> <!-- -->van '
            f'PS5 Slim</div></a><p>van</p><span><span></span>{prijs}</span>')


class Lezen(unittest.TestCase):
    def test_prijsgrens_en_voorraad(self):
        t, n = c.lees(pagina(product(1, 849, "InStock"), product(2, 899.99, "LimitedAvailability"),
                             product(3, 900, "InStock"), product(4, 500, "OutOfStock")), 900)
        self.assertEqual((set(t), n), ({"nieuw-1", "nieuw-2"}, 4))

    def test_tweedekans(self):
        t, _ = c.lees(pagina(product(1, 849, "OutOfStock"), extra=tweedekans(1, "799<!-- -->,-")
                             + tweedekans(2, "1.520<!-- -->,-") + tweedekans(3, "812,50")), 900)
        self.assertEqual({k: v["prijs"] for k, v in t.items()}, {"tweedekans-1": 799, "tweedekans-3": 812.5})

    def test_kapotte_pagina(self):
        goed = pagina(product(1, 849, "InStock"))
        for fout in ("<html></html>", goed.replace("</html>", ""),
                     pagina(product(1, 849, "InStock"), extra=tweedekans(1, "gratis"))):
            with self.assertRaises(c.Onleesbaar):
                c.lees(fout, 900)


class Melden(unittest.TestCase):
    def ronde(self, staat, *aanbod, ok=True):
        with mock.patch.object(c, "notify", return_value=ok) as n:
            c.verwerk({"a": {"naam": "PS5", "prijs": p, "url": "u", "soort": "nieuw"} for p in aanbod}, staat)
        return [x.args[0].split(" (")[0] for x in n.call_args_list]

    def test_verloop(self):
        s = {}
        self.assertEqual(self.ronde(s, 849), ["🚨 TE KOOP €849"])
        self.assertEqual(self.ronde(s, 849), [])          # niet dubbel
        self.assertEqual(self.ronde(s, 799), ["📉 Goedkoper €799"])
        self.assertEqual(self.ronde(s), [])               # één keer gemist: afwachten
        self.assertEqual(self.ronde(s), ["Weer weg"])
        self.assertEqual(self.ronde(s, 849), ["🚨 TE KOOP €849"])

    def test_mislukte_melding_wordt_herhaald(self):
        s = {}
        self.ronde(s, 849, ok=False)
        self.assertEqual(self.ronde(s, 849), ["🚨 TE KOOP €849"])


if __name__ == "__main__":
    unittest.main()
