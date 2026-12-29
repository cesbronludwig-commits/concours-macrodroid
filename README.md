# Concours Instagram pour MacroDroid

Récupère automatiquement les concours Instagram publiés sur :
- [Le Démon du Jeu](https://www.ledemondujeu.com/concours-instagram-1.html)
- [Concours-du-Net](https://www.concours-du-net.com/concours-instagram)

Génère un JSON ultra-léger exactement au format attendu par MacroDroid, mis à jour **3 fois par jour** via GitHub Actions (sans troncature et sans IA locale).

## Format de sortie (`concours.json` et `nouveaux.json`)

Tableau JSON où chaque entrée correspond à un dictionnaire `concours[i]` :

```json
[
  {
    "id": "DhQbYY1tP10",
    "ajoute_le": "29/12/2026",
    "amis": 1,
    "date": "03/01/2027",
    "description": "...",
    "instruction": "en indiquant le cadeau qui vous fait envie",
    "nb_suivre": 1,
    "principe": "Suivez le compte + Taguez 1 ami(e) + Commentez \"en indiquant le cadeau qui vous fait envie\"",
    "publiant": "qwetch",
    "republie": "Non",
    "suivre": "qwetch.official",
    "url": "https://www.instagram.com/qwetch.official/p/DhQbYY1tP10/"
  }
]
```

- `concours.json` : tous les concours **actifs** (non expirés et publiés depuis **≤ 7 jours**), dédupliqués par `id` unique et triés par date de fin croissante.
- `nouveaux.json` : uniquement les concours **jamais vus** lors de l'exécution précédente.

## Utilisation dans MacroDroid

Dans ta macro (à 12h00 ou plus souvent), remplace tes `HTTP GET` actuels par un **seul** `HTTP GET` vers :

```
https://raw.githubusercontent.com/cesbronludwig-commits/concours-macrodroid/main/concours.json
```

(ou `nouveaux.json` si tu ne veux traiter que les nouveautés), puis parse le JSON directement dans ton tableau `concours`. Utilise `concours[i][id]` dans un dictionnaire `deja_faits` côté MacroDroid pour ne jamais refaire deux fois le même concours.

> **Astuce** : le dépôt est **public**, donc l'URL `raw.githubusercontent.com` fonctionne sans aucun jeton.

## Configuration

Variables modifiables dans `.github/workflows/scrape.yml` :
- `DEMON_MAX_PAGES` (défaut `2`) : nombre de pages à lire sur Le Démon du Jeu (~50 concours/page).
- `CDN_MAX_PAGES` (défaut `3`) : nombre de pages à lire sur Concours-du-Net (~12 concours/page).
- `MAX_AGE_DAYS` (défaut `7`) : supprime automatiquement les concours de plus de 7 jours (`0` pour désactiver).
- `COUNT_PARTAGE_AS_REPUBLIE` (défaut `0`) : mettre à `1` si tu veux que la mention « Partagez » passe `republie` à `"Oui"`.

## Fréquence (GitHub Actions)

Le cron est réglé sur `50 6,10,16 * * *` (UTC) :
- **Hiver (UTC+1)** : 07h50, **11h50**, 17h50 (Paris)
- **Été (UTC+2)** : 08h50, **12h50**, 18h50 (Paris)

*(En été, si tu veux impérativement une mise à jour avant 12h00, remplace par `50 5,9,15 * * *` ou ajoute `9` à la liste : `50 5,9,10,15 * * *`.)*

## Test local

```bash
pip install -r requirements.txt
python scraper.py
```
