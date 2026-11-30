# Dashboard bénéficiaires — version agrégée et sécurisée

Cette version **ne charge pas le fichier Excel dans Streamlit** et **ne lit jamais les lignes de bénéficiaires**. Le tableau brut reste dans Neon, tandis que l’application utilise seulement des vues SQL agrégées.

## Architecture

```text
Excel / collecte
      ↓ import privé
Neon : public.benef_124 (table brute, accès interdit au dashboard)
      ↓ agrégation SQL
Neon : analytics.v_* (vues sans données individuelles)
      ↓ rôle dashboard_reader en lecture seule
Streamlit : graphiques, KPI et exports agrégés
```

## Identité visuelle

L’interface utilise la palette FAO demandée : bleu principal `#116AAB`, bleu clair `#E5ECF4`, gris foncé `#545454`, gris clair `#F2F2F2`, orange `#F58320` et bleu de légende `#1C4767`. Les KPI sont présentés sous forme de cartes professionnelles, sans icône de dashboard.

## Protections intégrées

- le rôle `dashboard_reader` n’a aucun droit sur `public.benef_124` ;
- l’application utilise une liste fermée de requêtes vers les vues `analytics` ;
- les groupes de moins de **5** enregistrements sont supprimés ;
- les contrôles qualité entre 1 et 4 cas sont affichés comme `<5` sans valeur exacte ;
- les vues excluent noms, téléphones, CIN, photos, biométrie, identifiants, GPS, villages et communes détaillées ;
- aucun upload Excel n’est proposé ;
- seuls les agrégats déjà affichés sont exportables.

> L’agrégation n’est pas une anonymisation mathématique complète. Adaptez le seuil `k` et les dimensions aux règles de votre organisation, surtout pour les données de santé ou de vulnérabilité.

## 1. Préparer Neon

La table `public.benef_124` doit déjà exister avec les noms courts créés précédemment, notamment `beneficiary_gender`, `beneficiary_age`, `hh_size`, `region_name`, `district_name` et `registered_at`.

Dans **Neon → SQL Editor**, avec le compte propriétaire :

1. exécuter `sql/01_aggregate_views.sql` (le script actualise les vues et supprime la vue obsolète de la version précédente) ;
2. exécuter `sql/02_dashboard_role.sql` ;
3. définir un mot de passe fort pour le rôle, uniquement dans Neon :

```sql
ALTER ROLE dashboard_reader WITH PASSWORD 'VOTRE_MOT_DE_PASSE_FORT';
```

Ne stockez pas ce mot de passe dans GitHub.

## 2. Configurer la connexion locale

Copier le modèle :

```powershell
Copy-Item .streamlit\secrets.toml.example .streamlit\secrets.toml
```

Dans `.streamlit/secrets.toml`, utiliser **la chaîne de connexion de `dashboard_reader`**, pas celle du propriétaire :

```toml
DATABASE_URL = "postgresql://dashboard_reader:mot_de_passe@hote/base?sslmode=require"
```

Le fichier réel `secrets.toml` est ignoré par Git.

## 3. Lancer avec VS Code sous Windows

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
py -m pip install --upgrade pip
py -m pip install -r requirements.txt
py -m streamlit run app.py
```

Puis ouvrir `http://localhost:8501`.

## 4. Publier sur GitHub et Streamlit Cloud

Publier uniquement le code :

```powershell
git init
git add .
git commit -m "Dashboard agrégé sans données bénéficiaires"
git branch -M main
git remote add origin URL_DU_DEPOT
git push -u origin main
```

Dans Streamlit Community Cloud, ajouter `DATABASE_URL` dans **App settings → Secrets**. Ne jamais envoyer `.streamlit/secrets.toml`, l’Excel ou un export brut.

## 5. Vérifications recommandées

Dans Neon, tester le rôle restreint :

```sql
SET ROLE dashboard_reader;
SELECT * FROM analytics.v_dashboard_kpis; -- doit réussir
SELECT * FROM public.benef_124 LIMIT 1;    -- doit échouer
RESET ROLE;
```

Si la seconde requête réussit, vérifiez qu’aucun droit n’est accordé à `PUBLIC` ou via un autre rôle hérité, et n’utilisez pas cette connexion dans Streamlit.

## Fichiers

- `app.py` : interface Streamlit et requêtes agrégées autorisées ;
- `sql/01_aggregate_views.sql` : vues de synthèse avec seuil `k=5` ;
- `sql/02_dashboard_role.sql` : rôle de lecture et permissions ;
- `.streamlit/secrets.toml.example` : modèle sans secret ;
- `.gitignore` : bloque secrets, Excel, CSV et dossiers de données.
