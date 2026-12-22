import os
import re
import time
import statistics
import urllib.parse
import requests
from bs4 import BeautifulSoup
from supabase import create_client, Client

# Configuration depuis les secrets GitHub
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")
SCRAPERAPI_KEY = os.environ.get("SCRAPERAPI_KEY")

if not SUPABASE_URL or not SUPABASE_KEY:
    raise ValueError("Les variables d'environnement SUPABASE_URL et SUPABASE_KEY sont requises.")

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7",
}

# Mots-clés bloqués partout (accessoires, lots, fausses cartes)
BANNED_COMMON = [
    "shop on ebay", "vide", "uniquement", "protection", "acrylique", "acrylic",
    "boite vide", "box vide", "empty", "sleeves", "proxy", "custom", "fan art",
    "lot ", "x2", "x3", "x4", "x5", "x6", "x8", "x10", "case", "carton",
]

# Mots-clés bloqués uniquement pour le scellé (100% FR)
BANNED_FOREIGN_LANG = [
    "jap", "japonais", "jp ", "coréen", "coreen", "korean", "kr ", "chinois",
]

def extract_price(price_text: str):
    """Nettoie le texte d'un prix eBay (ex: '149,90 EUR') et retourne un float."""
    if not price_text or "à" in price_text.lower():
        return None
    cleaned = price_text.replace("\xa0", "").replace(" ", "").replace("EUR", "").replace("€", "").strip()
    if "," in cleaned and "." in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    match = re.search(r"\d+(\.\d+)?", cleaned)
    if match:
        val = float(match.group(0))
        if 5.0 <= val <= 5000.0:
            return val
    return None

def get_ebay_median_price(query: str, type_article: str = "", max_retries: int = 2):
    """Récupère les annonces en vente sur eBay France (tri par pertinence) et retourne la médiane."""
    is_card = any(
        k in f"{type_article} {query}".lower()
        for k in ["carte", "raw", "grad", "psa", "pca", "bgs", "ccc", "cgc"]
    )

    if is_card:
        search_query = query
        banned = BANNED_COMMON
    else:
        search_query = f"{query} FR" if "fr" not in query.lower().split() else query
        banned = BANNED_COMMON + BANNED_FOREIGN_LANG

    encoded = urllib.parse.quote_plus(search_query)
    # Tri par pertinence (sans &_sop=15)
    ebay_url = f"https://www.ebay.fr/sch/i.html?_nkw={encoded}"

    is_display_search = "display" in type_article.lower() or "display" in query.lower()

    for attempt in range(1, max_retries + 1):
        try:
            if SCRAPERAPI_KEY:
                params = {
                    "api_key": SCRAPERAPI_KEY,
                    "url": ebay_url,
                }
                resp = requests.get("https://api.scraperapi.com/", params=params, timeout=60)
            else:
                resp = requests.get(ebay_url, headers=HEADERS, timeout=15)

            if resp.status_code == 200:
                soup = BeautifulSoup(resp.text, "html.parser")
                items = soup.select(".s-item")
                if not items:
                    items = soup.select(".s-card, li.s-card")

                print(f"  [DEBUG] Titre page : {soup.title.string.strip() if soup.title and soup.title.string else 'Aucun'}")
                print(f"  [DEBUG] Mode : {'CARTE (multilingue)' if is_card else 'SCELLÉ (FR)'} | Éléments : {len(items)}")

                prices = []

                for item in items:
                    title_el = item.select_one(".s-item__title, .s-card__title")
                    price_el = item.select_one(".s-item__price, .s-card__price")
                    if not title_el or not price_el:
                        continue

                    raw_title = title_el.get_text(strip=True)
                    raw_price = price_el.get_text(strip=True)
                    title = raw_title.lower()

                    if any(word in title for word in banned):
                        continue
                    if not is_display_search and "display" in title:
                        continue

                    price = extract_price(raw_price)
                    if price:
                        prices.append(price)

                    if len(prices) >= 10:
                        break

                if not prices:
                    return None

                print(f"  [DEBUG] Prix retenus ({len(prices)}) : {prices}")
                return round(statistics.median(prices), 2)

            print(f"  [HTTP {resp.status_code}] pour '{search_query}' (tentative {attempt}/{max_retries}) -> {resp.text[:200]}")
            if attempt < max_retries:
                time.sleep(3)

        except Exception as e:
            print(f"  [Erreur] pour '{search_query}' (tentative {attempt}/{max_retries}) : {e}")
            if attempt < max_retries:
                time.sleep(3)

    return None

def main():
    print("Chargement de l'inventaire depuis Supabase...")
    response = supabase.table("inventaire").select("*").execute()
    rows = response.data or []
    print(f"{len(rows)} lignes trouvées dans la table 'inventaire'.")

    if not SCRAPERAPI_KEY:
        print("⚠️ Attention : SCRAPERAPI_KEY non détectée, tentative en direct (risque de HTTP 403).")

    updated_count = 0
    skipped_sold = 0
    skipped_outlier = 0
    price_cache = {}

    for row in rows:
        item_id = row.get("id")
        statut = str(row.get("statut") or "").strip().lower()
        if statut == "vendu":
            skipped_sold += 1
            continue

        type_article = (row.get("type") or "").strip()
        nom = (row.get("nom") or row.get("produit") or "").strip()
        query = f"{type_article} {nom}".strip()
        if not query or item_id is None:
            continue

        prix_achat = row.get("prixAchat")
        try:
            prix_achat = float(prix_achat) if prix_achat is not None else None
        except (ValueError, TypeError):
            prix_achat = None

        print(f"\nRecherche eBay : {query}")

        if query in price_cache:
            median_price = price_cache[query]
            print(f"  -> (En cache) Prix réutilisé : {median_price} €")
        else:
            median_price = get_ebay_median_price(query, type_article=type_article)
            price_cache[query] = median_price
            time.sleep(2)

        if median_price is not None:
            # Garde-fou : ignore si le prix trouvé est à -70% ou moins par rapport au prix d'achat
            if prix_achat and prix_achat > 0:
                min_ok = prix_achat * 0.30
                if median_price <= min_ok:
                    print(f"  -> ⚠️ Aberration basse ({median_price} € <= {round(min_ok, 2)} €, soit -70% ou moins vs achat {prix_achat} €), ignoré !")
                    skipped_outlier += 1
                    continue

            supabase.table("inventaire").update({"prixMarche": median_price}).eq("id", item_id).execute()
            print(f"  -> Mis à jour dans Supabase : {median_price} €")
            updated_count += 1
        else:
            print("  -> Aucun prix exploitable trouvé (ignoré)")

    print(f"\nTerminé ! {updated_count} mis à jour, {skipped_sold} vendus ignorés, {skipped_outlier} aberrations écartées.")

if __name__ == "__main__":
    main()
