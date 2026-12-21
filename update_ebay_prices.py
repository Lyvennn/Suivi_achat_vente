import os
import re
import statistics
import time
import urllib.parse
import requests
from bs4 import BeautifulSoup
from supabase import create_client, Client

SUPABASE_URL = os.environ["SUPABASE_URL"]
SUPABASE_KEY = os.environ["SUPABASE_KEY"]
supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "fr-FR,fr;q=0.9",
}


def extract_price(text: str):
    """Extrait un prix numérique en euros depuis une chaîne eBay (ex: '115,00 EUR')."""
    if not text or "à" in text:  # Ignore les fourchettes '10,00 à 20,00 EUR'
        return None
    cleaned = text.replace("\xa0", "").replace(" ", "").replace("EUR", "").replace("€", "")
    cleaned = cleaned.replace(",", ".")
    match = re.search(r"\d+(\.\d{1,2})?", cleaned)
    return float(match.group(0)) if match else None


def get_ebay_median_price(query: str):
    """Récupère les ventes réussies eBay France et retourne la médiane."""
    encoded = urllib.parse.quote_plus(query)
    url = f"https://www.ebay.fr/sch/i.html?_nkw={encoded}&LH_Sold=1&LH_Complete=1&_sop=13"

    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        if resp.status_code != 200:
            print(f"  [HTTP {resp.status_code}] pour '{query}'")
            return None

        soup = BeautifulSoup(resp.text, "html.parser")
        prices = []

        for item in soup.select(".s-item"):
            title_el = item.select_one(".s-item__title")
            price_el = item.select_one(".s-item__price")
            if not title_el or not price_el:
                continue

            title = title_el.get_text(strip=True).lower()
            # Filtre anti-bruit (boîtes vides, cartes à l'unité, code online, lot)
            if any(bad in title for bad in ["vide", "empty", "code", "carte seule", "sleeve", "protection"]):
                continue

            val = extract_price(price_el.get_text(strip=True))
            if val and val >= 5:  # Ignore les prix aberrants < 5 €
                prices.append(val)

        if not prices:
            return None

        # On prend les 15 dernières ventes réussies max pour rester sur le prix actuel
        recent = prices[:15]
        return round(statistics.median(recent), 2)

    except Exception as e:
        print(f"  [Erreur] pour '{query}': {e}")
        return None


def main():
    # On ne récupère que les articles qui ne sont pas vendus
    res = supabase.table("inventaire").select("id, nom, statut, prixAchat").execute()
    items = [it for it in (res.data or []) if "vendu" not in (it.get("statut") or "").lower()]

    print(f"{len(items)} articles en stock à vérifier...")

    for it in items:
        nom = (it.get("nom") or "").strip()
        if not nom:
            continue

        print(f"Recherche eBay : {nom}")
        median = get_ebay_median_price(nom)

        if median is not None:
            supabase.table("inventaire").update({"prixMarche": median}).eq("id", it["id"]).execute()
            print(f"  -> Mis à jour : {median} €")
        else:
            print("  -> Aucun prix exploitable trouvé (ignoré).")

        # Pause pour éviter d'être bloqué par eBay
        time.sleep(3)


if __name__ == "__main__":
    main()
