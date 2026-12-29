import sys
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import scraper


class TestNormalizationAndIds(unittest.TestCase):
    def test_normalize_instagram_urls(self):
        self.assertEqual(
            scraper.normalize_instagram_url("/www.instagram.com/tossit_game/p/Dg0EtovlznJ/"),
            "https://www.instagram.com/tossit_game/p/Dg0EtovlznJ/",
        )
        self.assertEqual(
            scraper.normalize_instagram_url("https://instagram.com/p/DhfBhRtDY-j?igsh=abc&utm_source=x"),
            "https://www.instagram.com/p/DhfBhRtDY-j/",
        )
        self.assertEqual(
            scraper.normalize_instagram_url("https://www.instagram.com/laruee.fr"),
            "https://www.instagram.com/laruee.fr/",
        )
        self.assertEqual(
            scraper.normalize_instagram_url("/www.maty.com/jeu-instagram.html?utm_source=foo"),
            "",
        )
        self.assertEqual(scraper.normalize_instagram_url(""), "")

    def test_extract_ig_info(self):
        self.assertEqual(
            scraper.extract_ig_info("https://www.instagram.com/tossit_game/p/Dg0EtovlznJ/"),
            ("Dg0EtovlznJ", "tossit_game"),
        )
        self.assertEqual(
            scraper.extract_ig_info("https://www.instagram.com/tclfrance/reel/DhGL8K6y38E/"),
            ("DhGL8K6y38E", "tclfrance"),
        )
        self.assertEqual(
            scraper.extract_ig_info("https://www.instagram.com/p/DhVC5wIiMa9/"),
            ("DhVC5wIiMa9", ""),
        )
        self.assertEqual(
            scraper.extract_ig_info("https://www.instagram.com/laruee.fr/"),
            ("profile_laruee.fr", "laruee.fr"),
        )
        cid, handle = scraper.extract_ig_info("https://www.instagram.com/explore/")
        self.assertTrue(cid.startswith("url_"))
        self.assertEqual(handle, "")


class TestDateParsing(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 29)

    def test_absolute_dates(self):
        self.assertEqual(scraper.parse_date_fr("Clôture le 31/12/2026"), ("31/12/2026", date(2026, 12, 31)))
        self.assertEqual(scraper.parse_date_fr("Fin le 32/13/2026"), ("", None))
        self.assertEqual(scraper.parse_date_fr("aucune date"), ("", None))

    def test_relative_dates(self):
        self.assertEqual(scraper.parse_published_date_fr("Publié aujourd'hui", self.today), ("29/12/2026", self.today))
        self.assertEqual(scraper.parse_published_date_fr("Publié il y a 3 heures", self.today), ("29/12/2026", self.today))
        self.assertEqual(scraper.parse_published_date_fr("Publié hier", self.today), ("28/12/2026", self.today - timedelta(days=1)))
        self.assertEqual(scraper.parse_published_date_fr("Publié il y a 1 jour", self.today), ("28/12/2026", self.today - timedelta(days=1)))
        self.assertEqual(scraper.parse_published_date_fr("Publié il y a 7 jours", self.today), ("22/12/2026", self.today - timedelta(days=7)))
        self.assertEqual(scraper.parse_published_date_fr("Publié il y a 2 semaines", self.today), ("15/12/2026", self.today - timedelta(days=14)))
        self.assertEqual(scraper.parse_published_date_fr("Ajouté le 22/12/2026", self.today), ("22/12/2026", date(2026, 12, 22)))


class TestPrincipeParsing(unittest.TestCase):
    def test_parse_amis_edge_cases(self):
        cases = [
            ('Suivez 2 comptes + Commentez les personnes avec qui vous partiriez', 1),
            ('Suivez le compte + Aimez la publication + Taguez 1 ami(e)', 1),
            ('Suivez 2 comptes + Aimez la publication + Taguez 1 ou plusieurs ami(e)s', 1),
            ('Suivez le compte + Aimez la publication + Taguez 2 ami(e)s', 2),
            ('Suivez le compte + Aimez la publication + Taguez 3 ami(e)s ou plus', 3),
            ('Suivez le compte + Aimez la publication + Partagez + Taguez', 1),
            ('Suivez le compte + Aimez la publication + Taguez des ami(e)s', 1),
            ("S'abonner, liker, suivre, taguer...", 1),
            ('Suivez le compte + Aimez la publication + Commentez "une note /10 au dessin"', 0),
            ('Suivez le compte + Aimez la publication + Commentez "mes 2 amis préférés"', 0),
            ('Suivez le compte + Aimez la publication', 0),
            ('', 0),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(scraper.parse_amis(text), expected)

    def test_parse_nb_suivre(self):
        cases = [
            ('Suivez 6 comptes + Taguez 2 ami(e)s', 6),
            ('Suivez 3 comptes + Aimez la publication', 3),
            ('Suivez le compte + Aimez la publication', 1),
            ("S'abonner, liker, suivre, taguer...", 1),
            ('Commentez "Je participe"', 0),
            ('Suivez le compte + Commentez "suivez 5 conseils"', 1),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(scraper.parse_nb_suivre(text), expected)

    def test_parse_republie_ignores_quotes(self):
        self.assertEqual(scraper.parse_republie('Suivez le compte + Republiez + Commentez "le lot"'), "Oui")
        self.assertEqual(scraper.parse_republie('Suivez le compte + Partager en story'), "Oui")
        self.assertEqual(scraper.parse_republie('Suivez le compte + Partagez + Taguez 2 ami(e)s'), "Non")
        self.assertEqual(scraper.parse_republie('Suivez le compte + Commentez "republier ce souvenir"'), "Non")

    def test_parse_instruction_no_false_positives(self):
        self.assertEqual(
            scraper.parse_instruction('Suivez le compte + Aimez la publication + Commentez "avec qui vous rêvez de partager cette escapade"'),
            "avec qui vous rêvez de partager cette escapade",
        )
        self.assertEqual(
            scraper.parse_instruction("Suivez le compte + Aimez la publication + Commentez"),
            "",
        )
        self.assertEqual(
            scraper.parse_instruction("Suivez 3 comptes + Aimez la publication + Taguez 1 ami(e) + 1 question"),
            "Répondre à une question",
        )
        self.assertEqual(
            scraper.parse_instruction("Suivez 4 comptes + Aimez la publication + Taguez 3 ami(e)s + Ayez un compte public"),
            "Compte public requis",
        )
        self.assertEqual(
            scraper.parse_instruction('Suivez 2 comptes + Aimez et Enregistrez la publication + Taguez 1 ami(e)'),
            "Enregistrer la publication",
        )
        self.assertEqual(
            scraper.parse_instruction("Suivez le compte + Taguez 1 ami(e). Vous pouvez jouer tous les jours"),
            "Participation quotidienne",
        )
        self.assertEqual(
            scraper.parse_instruction("Aimez la publication + Partagez + Commentez avec #Payet"),
            "avec #Payet ; Partager la publication",
        )
        self.assertEqual(
            scraper.parse_instruction("Calendrier de l'Avent. Chaque jour une nouvelle publication. Le principe peut parfois changer : commentez, partager, aimez, répondez à une question, etc."),
            "Calendrier de l'Avent (règle variable selon le jour)",
        )


class TestMergeAndFilter(unittest.TestCase):
    def setUp(self):
        self.today = date(2026, 12, 29)
        self.orig_max_age = scraper.MAX_AGE_DAYS
        scraper.MAX_AGE_DAYS = 7

    def tearDown(self):
        scraper.MAX_AGE_DAYS = self.orig_max_age

    def _make_item(self, cid, end_d, pub_d, source="ledemondujeu", richness=2, handle="brand", url=None, desc="lot", instr=""):
        return {
            "id": cid,
            "ajoute_le": pub_d.strftime("%d/%m/%Y") if pub_d else "",
            "amis": 2 if richness == 2 else 1,
            "date": end_d.strftime("%d/%m/%Y") if end_d else "",
            "description": desc,
            "instruction": instr,
            "nb_suivre": 2 if richness == 2 else 1,
            "principe": "Suivez 2 comptes + Taguez 2 ami(e)s" if richness == 2 else "S'abonner...",
            "publiant": "Brand",
            "republie": "Non",
            "suivre": handle,
            "url": url or f"https://www.instagram.com/{handle + '/' if handle else ''}p/{cid}/",
            "_date_obj": end_d,
            "_pub_date_obj": pub_d,
            "_dedup_key": cid,
            "_source": source,
            "_richness": richness,
        }

    def test_dedup_prefers_demon_and_earliest_pub_date(self):
        cdn = self._make_item("ABC123", date(2027, 1, 5), date(2026, 12, 20), source="concours-du-net", richness=1, handle="")
        demon = self._make_item("ABC123", date(2027, 1, 5), date(2026, 12, 28), source="ledemondujeu", richness=2, handle="realbrand")
        kept, expired, too_old = scraper.merge_and_deduplicate([cdn, demon], self.today, {})
        # Earliest pub date is 20/12 => 9 days old => dropped!
        self.assertEqual(len(kept), 0)
        self.assertEqual(expired, 0)
        self.assertEqual(too_old, 1)

    def test_dedup_merges_and_keeps_7_day_boundary(self):
        cdn = self._make_item("XYZ789", date(2027, 1, 5), date(2026, 12, 22), source="concours-du-net", richness=1, handle="")
        demon = self._make_item("XYZ789", date(2027, 1, 5), date(2026, 12, 28), source="ledemondujeu", richness=2, handle="realbrand", instr="note")
        kept, expired, too_old = scraper.merge_and_deduplicate([cdn, demon], self.today, {})
        self.assertEqual(len(kept), 1)
        self.assertEqual(expired, 0)
        self.assertEqual(too_old, 0)
        self.assertEqual(kept[0]["suivre"], "realbrand")
        self.assertEqual(kept[0]["amis"], 2)
        self.assertEqual(kept[0]["ajoute_le"], "22/12/2026")
        self.assertEqual(kept[0]["url"], "https://www.instagram.com/realbrand/p/XYZ789/")

    def test_first_seen_fallback_and_expiry(self):
        old_unknown = self._make_item("OLD1", date(2027, 1, 5), None)
        expired_item = self._make_item("EXP1", date(2026, 12, 28), date(2026, 12, 28))
        first_seen = {"OLD1": "2026-12-20"}
        kept, expired, too_old = scraper.merge_and_deduplicate([old_unknown, expired_item], self.today, first_seen)
        self.assertEqual(kept, [])
        self.assertEqual(expired, 1)
        self.assertEqual(too_old, 1)

    def test_macrodroid_entry_schema(self):
        item = self._make_item("SCH1", date(2027, 1, 2), date(2026, 12, 29))
        entry = scraper.to_macrodroid_entry(item)
        expected_keys = [
            "id",
            "ajoute_le",
            "amis",
            "date",
            "description",
            "instruction",
            "nb_suivre",
            "principe",
            "publiant",
            "republie",
            "suivre",
            "url",
        ]
        self.assertEqual(list(entry.keys()), expected_keys)
        self.assertIsInstance(entry["amis"], int)
        self.assertIsInstance(entry["nb_suivre"], int)
        for k in expected_keys:
            if k not in ("amis", "nb_suivre"):
                self.assertIsInstance(entry[k], str)


if __name__ == "__main__":
    unittest.main()
