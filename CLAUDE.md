# docpin

**Le dépôt est public** (<https://github.com/elphono/docpin>). Il s'est appelé `annotate-workflow`, puis `redmargin`
(2026-10-06), avant `docpin` : un nom qui dit ce que l'outil fait. La commande reste `annotate` et le paquet Python aussi ; le dossier local garde l'ancien
nom, parce que le renommer casserait ce qui en porte le chemin — les shebangs du `.venv`. Sur la
machine de l'auteur, l'unité systemd et le raccourci de la pastille passent par le plugin depuis le
2026-10-12, et aucun hook ne pointe plus le clone. Le README et la ROADMAP sont
la vitrine ; ce fichier est le mode d'emploi de qui modifie le code.

Successeur du pont papier de remarkable-sync (dépôt privé de l'auteur), sans tablette. **Le besoin** : quand une
session Claude Code produit un document HTML, son lecteur l'annote dans son navigateur, et les
annotations reviennent toutes seules **dans la conversation ouverte** qui l'a produit (ou, si
aucune n'attend, dans un onglet de terminal qui la reprend). Rester simple : faciliter l'échange
entre l'utilisateur et la session, via un document.

```
session Claude Code ── Write/Edit docs/x.html
        │  hook PostToolUse  hooks/register-on-write.py
        ▼
annotate register x.html --session <id> --cwd <dépôt> --hook
        │  ~/.local/share/annotate/registry.json
        │  et, à la session : « lance `annotate wait <doc>` en arrière-plan »
        ▼
session ── annotate wait <doc>  (commande d'arrière-plan : POST …/wait, tenu par le démon)
        ┊
démon `annotate serve` (127.0.0.1:8765, service systemd utilisateur)
        │  GET /docs/<id> : le HTML du disque + overlay (annotate.js)
        ▼
navigateur Windows ── Alt+clic → épingle + note ── PUT /api/docs/<id>/annotations
        │  « Send to session » (barre, page d'accueil ou `annotate send <id>`)
        ▼
une session attend ? ── oui ─► `annotate wait` rend les notes et sort : Claude Code réveille
        │                     LA conversation ouverte, qui corrige x.html puis relance wait
        ├─ non, mais la session est OUVERTE ─► les notes sont postées dans sa boîte de
        │                     réception (socket de messagerie entre sessions) ; elle les
        │                     reçoit derrière un dialogue Approve / Deny, puis relance wait
        └─ non, et elle n'est ouverte nulle part ─► onglet Windows Terminal :
                  `claude --resume <session>` interactif (session neuve si elle a disparu)
```

**Une page peut aussi remettre un texte à sa session** (0.10.0) : certaines pages servies ne sont pas
de la prose à annoter mais des outils (des cases cochées), dont l'état n'avait que le presse-papier
pour sortir.

```
script de la page ── window.docpin.send(text)      l'overlay pose window.docpin, puis
        │                                          « docpin:ready » sur document, une fois
        │  POST /api/docs/<id>/message {text}      mêmes gardes que toute requête qui modifie
        ▼
Sender.message ── les trois voies des notes, dans le même ordre : l'attente, la boîte de
        │         réception de la session ouverte, l'onglet qui la reprend
        │  la session reçoit le titre, le chemin, la provenance (le script de la page, au clic
        │  de l'utilisateur, à traiter selon les instructions du projet pour ce document), le
        │  texte mot pour mot entre deux lignes repères, puis la relance d'`annotate wait`
        └─ aucune annotation, ni statut, ni `sent_at`, ni référence : « Resend » n'y voit rien ;
           un échec ne note rien, la promesse est rejetée avec la raison
```

Le contrat `window.docpin` est figé : une autre page s'appuie dessus telle quelle. Une page ouverte
hors de docpin n'en a pas.

**Deux voies d'entrée au registre, et il les faut toutes les deux** :

| Voie | Ce qu'elle voit | Ce qu'elle apporte |
|---|---|---|
| le hook (push) | les `Write` et `Edit` d'une session | la session à coup sûr, et la consigne `annotate wait` |
| le parcours du démon (toutes les 30 s) | tout document des dossiers suivis écrit **depuis son premier passage** | ce que Bash écrit (`cp` depuis un scratchpad, scripts, sous-agents) ; la session est retrouvée dans les transcripts |

Mesuré le 2026-10-05 : un `docs/<nom>.html` d'un dépôt du workspace, composé par un
sous-agent dans son scratchpad puis copié par `cp`, n'est jamais passé par le hook. **Rien
d'antérieur au premier passage n'est repris** (décision du 2026-10-05) : `scan.json` garde le
début du dernier passage, si bien qu'un fichier écrit démon arrêté est trouvé au démarrage
suivant, et qu'un document oublié ne revient que s'il est réécrit. `figures/` est exclu des deux
voies : ce sont les sources HTML des images d'un document.

**Les dossiers suivis se choisissent sur la page d'accueil** (décision du 2026-10-07, `folders.py`,
`~/.local/share/annotate/folders.json`). Par défaut, un seul : les `docs/` du workspace. Un dossier
ajouté — n'importe lequel sous `~` — suit **tout** `.html` en dessous, hors `build/`,
`node_modules/`, `figures/`, `.claude/`… Mesuré ce jour-là : ce qui échappait était hors de la règle
`docs/` (`~/.claude/sync/docs/`, un `rapports/` de dépôt), jamais un raté du parcours. **La règle ne
vit qu'à un endroit** : le hook passe tout `.html` à `annotate register --hook`, qui demande
`folders.wanted` ; il n'en garde aucune copie.

**Un dossier exclu l'emporte sur tout dossier suivi** (2026-10-19, liste `excluded` de
`folders.json`) : une session qui construit une application écrit des `.html` qui sont ses pages,
pas des documents, et ils entraient dans la liste. Mêmes règles qu'un dossier suivi (sous `~`,
absolu, existant) ; `folders.wanted` le consulte, donc le hook, le parcours, le rescan et
`is-document` (que le contrôle d'eli appelle) aussi, sans autre copie. Exclure un dossier passe aussitôt en
« Unmanage » les documents listés dessous (`forgotten.json`), sauf les protégés
(`registry.protection`, voir le rescan) ; retirer l'exclusion ne les ramène pas tant qu'ils ne
sont pas réécrits.

**Le rattrapage est celui de l'utilisateur, et il est borné** : « Rescan » (page d'accueil,
`annotate rescan`) et l'ajout d'un dossier prennent les fichiers des N derniers jours (7 par défaut)
— un rattrapage complet aurait ramené 100 documents d'un coup. Il ne ramène pas un document passé en
« Unmanage » tant qu'il n'a pas été réécrit (`forgotten.json`, date du fichier au moment de
l'oubli). Le passage régulier, lui, ne rattrape toujours rien.

**« Rescan » fait aussi le ménage** (2026-10-19, `scanner.rescan` = `catch_up` + `prune`) : la
liste devient les documents de la fenêtre, ceux dont le fichier est plus vieux passent en
« Unmanage » (sous `--folder D` seulement, si donné), et reviennent s'ils sont réécrits. L'ajout
d'un dossier, lui, ne retire rien. **Un lot ne prend jamais un document protégé**, et la règle
n'a qu'une copie (`registry.protection`, servie à la page dans `protected`) : une session qui
écoute, le statut `delivered`, des notes non envoyées (qu'un Unmanage effacerait). **Un fichier
manquant n'est jamais protégé** (décision du 2026-10-20) : « file missing » l'emporte sur toute
autre étiquette, et les trois lots (rescan, exclusion, Cleanup files) le prennent, le rescan quelle
que soit sa fenêtre, puisqu'il n'a plus de date. La ligne de commande demande au démon (en lecture)
qui écoute ; sans démon, personne. Le rapport dit ajoutés, retirés, gardés.

**Un document dont le fichier a disparu quitte la liste au passage suivant du démon** (décision du
2026-11-18, `scanner.drop_gone`, appelé à chaque tour de `scanner.run`). Mesuré ce jour-là : 457
« file missing » en deux semaines, tous venus de copies temporaires d'un dépôt du workspace (`git
worktree add` à côté du clone, pour une campagne de mutation ou une suite de tests, hors de
`.claude/worktrees/` que le parcours ignore déjà), dont le `docs/` avait été enregistré puis
supprimé avec la copie ; l'utilisateur les a crus revenus après son « Cleanup files ». Ce passage
n'est demandé par personne : il garde donc ce que `registry.protection` garderait si le fichier
était là (notes non envoyées, session qui écoute, `delivered`), quand les lots de l'utilisateur,
eux, prennent un fichier manquant quoi qu'il porte. Le fichier réécrit, le document revient comme
tout nouveau document (le retrait ne l'inscrit pas dans `forgotten.json`, faute de date).

**« Cleanup files » vide un groupe de la page** (`cleanup.py`, bouton à droite de l'en-tête de
chaque groupe : celui des documents sans session depuis le 2026-10-19, chaque session depuis le
2026-10-20 ; `annotate cleanup [--session ID]`) : après une confirmation dans la page qui compte
ce qui part (fichiers manquants signalés) et ce qui reste, les documents non protégés de CE groupe
passent en « Unmanage », en un lot (`POST /api/cleanup {session, ids}`, les ids montrés, filtre
actif compris ; le démon ne prend que ceux de cette session, quels que soient les ids). **Rien
n'est effacé au clic** : chaque fichier entre dans `cleanup.json` (date, taille, heure du
nettoyage) — un fichier manquant n'y entre pas, il n'y a rien à effacer —, et
le démon, au plus une fois par heure dans sa boucle de parcours, efface celui qui n'a pas bougé
depuis `CLEANUP_AFTER_DAYS` = 30 jours (`ANNOTATE_CLEANUP_AFTER_DAYS` pour les tests, la page lit
la valeur dans `/api/docs`). Un fichier touché (date ou taille) ou ré-enregistré (hook, parcours,
rescan, `register` : `registry.register` le retire de l'index) sort de l'index sans être effacé ;
un fichier hors de l'index ne l'est jamais. `annotate cleanup --list` montre les dates prévues,
`--run` applique ce qui est dû.

**« Cleanup session » efface une session fermée d'un coup** (2026-12-14, 0.13.0) : le bouton de l'en-tête d'un groupe de session fermée supprime tout de suite les fichiers de ses documents, les retire du registre, et retire sa conversation de `~/.claude` (`projects/*/<id>.jsonl`, le dossier voisin `projects/*/<id>/`, `file-history/<id>`, `session-env/<id>`), si bien que `claude --resume` ne la liste plus (`cleanup.clean_session`, `claude.remove_history`, `POST /api/sessions/<id>/cleanup`). Ce n'est pas « Cleanup files » : rien n'est désinscrit d'abord, et rien n'attend trente jours. La page demande une confirmation qui compte ce qui part. Une session ouverte est refusée en 409 avant qu'on touche à quoi que ce soit, parce que son processus réécrit son transcript pendant qu'il tourne. Un lien symbolique dans l'historique est retiré sans être suivi : sa cible, hors de l'historique, reste.

**« Rename » donne à une session fermée le titre que `/rename` lui donnerait** (2026-12-14, 0.13.0) : il ajoute une ligne à la fin du transcript, dans la forme que Claude Code écrit (`{"type":"custom-title","customTitle":…,"sessionId":…}`, JSON compact, accents non échappés, forme relevée le 2026-12-14 dans des transcripts de Claude Code 2.1.346), et la relit ensuite comme titre (`claude.rename`, `POST /api/sessions/<id>/rename`). Il refuse une session ouverte (409) : son processus écrit lui-même sa ligne de titre pendant qu'il tourne, et un ajout de ce côté pourrait s'y entrelacer. Il refuse aussi une session sans transcript sur cette machine (404), et un titre vide, de plus de 200 caractères, avec un caractère de contrôle (saut de ligne, tabulation) ou non textuel (400) ; dans tous ces cas, aucun octet du transcript ne bouge. Le titre enregistré est rendu sans espaces de bord.

**La pastille ne propose plus qu'une entrée, « Restart daemon »** (décision du 2026-12-09 : son
menu listait tous les documents suivis, et la liste devenait beaucoup trop longue trop vite). Un clic
droit n'offre que `systemctl --user restart <unité>`, par `wsl.exe` ; un restart démarre aussi une
unité arrêtée, c'est donc aussi le geste de démarrage. La couleur de l'icône et son info-bulle disent
toujours ce que tient le démon (un compte, jamais une liste), et un clic gauche ouvre la page
d'accueil. Plus de documents, de Rescan, de sous-menu Daemon ni de Quit dans la pastille :
`test_the_tray_menu_offers_only_restart_daemon`.

**La page d'accueil (`/`, ouverte d'un clic gauche sur la pastille) porte tous les autres
contrôles** : par document Open, Send to session, New session, Unmanage, Delete file ; les
dossiers suivis (ajout avec suggestions, retrait), les dossiers exclus (mêmes suggestions) et
Rescan ; « Cleanup files » dans l'en-tête de chaque groupe ; pour le démon Restart et Stop, demandés à systemd (`service.control`, `--no-block`, refusés si le
démon n'a pas été lancé par systemd). **Start n'y est pas, et ne peut pas y être** : un démon
arrêté ne sert plus de page où cliquer ; c'est le « Restart daemon » de la pastille qui le démarre.
Toute requête de la page qui modifie porte la garde du démon (`X-Annotate`, origine locale).
**Attach to session… / Detach** (2026-10-08) corrigent la session d'un document : un sélecteur
filtrable liste les conversations reprenables de la machine (`claude.sessions`, ouvertes
d'abord, au plus `SESSION_LIMIT` = 50), et `registry.attach` refuse en 400 un id que
`claude --resume` ne trouverait pas, sans toucher ni au statut ni aux notes.
**La puce de l'identifiant d'une session reprend cette session** (2026-11-18, 0.9.0) : sur un
groupe dont la session n'est pas ouverte, elle est un bouton ; un clic envoie
`POST /api/sessions/<session>/resume`, qui ouvre un onglet `claude --resume <id>` **sans prompt**
(l'utilisateur écrit le premier message), par l'ouvreur du `Sender`, dans le dossier du document
listé le plus récent de la session (`registry.usable_cwd`, comme « Send to session » ; jamais le
`cwd` du transcript, qui nomme un dossier de l'autre poste pour une conversation reçue). Sans prompt,
`terminal.py` n'écrit aucun fichier `.prompt` et ne passe aucun argument après l'id, pas même une
chaîne vide. Sur une session ouverte, la puce reste une étiquette : une session ouverte ne reçoit
jamais un second onglet, et la route le refuse aussi (409), comme une session non reprenable (409),
sans document listé (404) ou d'id mal formé (400). Un `terminal.TerminalError` est rendu en 500 avec
sa raison par `_route`, pour cette route comme pour la reprise d'une arrivée de la synchro, qui passe
elle aussi par l'ouvreur du `Sender` depuis la 0.9.1 (`test_resuming_an_arrival_opens_its_tab_through_the_daemons_opener`).

**La date de dernière utilisation d'un groupe de session** (2026-12-14, 0.13.0) : le groupe affiche « last used AAAA-MM-JJ HH:MM » sur la ligne du kicker, à droite de « Session » (0.13.1 : en puce, elle prenait une ligne de plus), la date du transcript le plus récent de la session, dans quelque dossier de projet qu'il ait été écrit, dans le fuseau du navigateur (`claude.last_active`, champ `last_active` des groupes de `/api/docs`). Un identifiant mal formé, qu'un caractère joker ferait correspondre à d'autres fichiers, n'a pas de date.

**Glisser un document sur un groupe le range sous cette session** (2026-12-14, 0.13.0) : une ligne de document déposée sur le groupe d'une autre session passe sous elle, par la route de « Attach to session… » (`POST /api/docs/<id>/session`) ; déposée sur le groupe des documents sans session, elle en sort. Un groupe dont la session n'est pas reprenable ne prend pas le dépôt : pas de surbrillance, curseur interdit, rien d'envoyé, parce que le rattachement refuserait (400). Un glisser qui part d'un bouton ou d'un lien ne déplace rien.

**Un document appartient à la dernière session qui l'a modifié** (décision du 2026-12-11, 0.12.0) : le hook enregistre sa session à chaque `Write` et `Edit`. Une écriture par Bash d'un document déjà connu, que le hook n'a pas vue, est trouvée par le parcours du démon : la date du fichier ne correspond plus à `seen_mtime`, la date que le registre a lue à son dernier enregistrement. Le document passe alors à son écrivain (`claude.writer_of`) s'il est retrouvé, et sinon rien ne bouge ; une date égale à `seen_mtime` (écriture vue par le hook) n'est jamais réattribuée. Les notes et les messages de page ne vont qu'à l'attente de cette session, ou à une attente d'une session inconnue ; une attente d'une autre session reste en place, sans rien recevoir ni compter (`Board.deliver`, `_serves`). Le hook ne se tait que devant une attente qui peut prendre ses notes : `GET /api/docs/<id>?session=<id>` ne compte que celle-là (`listening`).

**La page d'accueil classe les documents par session** : le titre de la
session (son `/rename`, sinon celui que Claude Code a généré, lus dans le transcript, de façon
incrémentale) et son dossier ; les documents sans session connue viennent en dernier.
**La page d'accueil range en outre les sessions par dépôt** (2026-10-09) : le dépôt git qui
contient le dossier où la session tourne (`registry.repository_of`, `.git` dossier ou fichier,
jamais au-dessus du home), sinon ce dossier lui-même, présenté comme « Folder ». C'est le dossier
de la **session** qui compte, pas celui du document.
Chaque section de dépôt et chaque groupe de session **se replie** d'un clic sur son en-tête ou
son chevron (2026-10-19) ; replié, l'en-tête garde son compte. Tout est ouvert par défaut ;
l'état vit dans le `localStorage` du navigateur, une clé par dépôt et par session
(`docpin.folded.repo:<…>`, `docpin.folded.session:<id>`), et en mémoire pour la vie de la page :
sans stockage (fenêtre privée, données bloquées), le repli marche jusqu'au rechargement.

**La page met en avant ce qui a changé depuis le dernier envoi** (2026-10-12, spec
`docs/2026-10-12-mise-en-avant-des-mises-a-jour.html`). Chaque envoi copie le fichier dans
`baselines/<id>.html` du dossier de données (`registry.take_baseline`, appelé par `Sender._settle`,
seul endroit où des notes deviennent envoyées) ; la page lit la copie et le fichier par
`GET /api/docs/<id>/baseline`, les compare bloc à bloc dans le navigateur (`static/diff.js`, pur), et
`static/changes.js` marque le nouveau et le modifié, replie les sections inchangées, compte ce qu'il
ne retrouve pas. « Mark as read » (`POST …/baseline`) avance la référence. Une copie impossible à
écrire **retire** la référence : comparer à une version plus ancienne marquerait comme neuf le déjà-lu.

**Une marque est un halo, rien d'autre** (2026-11-04, sur un vrai document : « c'est horrible […] on a
juste envie de cliquer sur Mark as read »). Le nouveau luit en vert, le modifié en bleu ciel, doucement
(`@keyframes annotate-glow` d'`annotate.css`) : plus d'étiquette NEW ou CHANGED, plus de bloc grisé,
rien de posé sur la page, donc rien qui puisse couvrir un texte. **Un passage retiré n'est plus dans la
page** : une ligne repliée du panneau (« ▸ 20 removed passages ») ouvre ses textes, chacun mène à
l'endroit où il était. Le texte d'avant d'un bloc modifié s'ouvre sous sa ligne quand le navigateur s'y
arrête. **Un changement dans un zoom fermé** (un `<dialog>` de document ELI) fait luire l'élément qui
l'ouvre (`data-zoom`), et le navigateur ouvre le zoom.

**Le panneau de l'overlay part replié en pastille** (2026-11-06 ; ouvert, il couvrait la droite de la
page et y a caché une épingle). La pastille ne montre que ce qui demande le lecteur : notes à envoyer,
note non envoyée sans passage (« lost »), changements avec ▲ ▼ et la position, « Reload » quand le
fichier a changé ; sans rien de cela, « Alt+click to annotate ». Un clic l'ouvre. Le choix vaut pour tous
les documents (`docpin.panel` du `localStorage`) ; sans stockage, la pastille.

**Une note envoyée est de l'historique** (même jour : « les anciennes notes qui apparaissent toutes en
haut à gauche »). Mesuré : 11 épingles sur 12 étaient ancrées dans un zoom fermé, sans boîte ;
`visibleBox` remontait jusqu'à `body`, d'où le tas en haut à gauche. Une épingle ne se pose plus que sur
son passage, ou sur le `<details>` fermé qui le tient ; sinon elle attend (`null`). Les épingles
envoyées sont cachées, « Show past notes (N) » les montre (par document, `localStorage`). **Une note
envoyée dont le passage a disparu ne s'affiche plus nulle part** : le sélecteur ne résout rien, ou le
texte cité n'est plus dans l'ancre (`anchorOf`, `quoteHolds` : le sélecteur est une position, après une
correction il peut nommer un autre élément). Elle reste dans le modèle, qu'un `PUT` réécrit en entier.
**Une note non envoyée, elle, ne disparaît jamais** : ancre perdue, elle reste listée dans la barre,
parce que personne ne l'a encore lue.

**Le dépôt est aussi une marketplace Claude Code** (2026-10-12, périmètre
`docs/2026-10-12-perimetre-du-plugin.html`) : un plugin, `docpin` à la racine (`.claude-plugin/`,
`hooks/hooks.json`, `bin/annotate`, le skill `skills/annotatable-documents/`). Le second, `visual-first`
(le style « visuel d'abord » et le contrôle des documents), est **passé dans eli le 2026-10-23**
(<https://github.com/elphono/eli>, marketplace à part) ; eli demande toujours à docpin ce qu'est un
document par `annotate is-document`, qui reste donc ici. Un plugin ne voit que son dossier : docpin est donc la racine, là où
vit `src/`. `bin/annotate` ne lance **jamais** le code du dossier de version, que Claude Code supprime
14 jours après une mise à jour : il le copie une fois par contenu sous `runtime/<empreinte>/` du dossier
de données (`runtime.py`), pointe `runtime/current` dessus — sauf si `current` nomme une version plus
haute — et exécute la copie avec le `python3` du système ; le démon d'une copie devient `stale` quand
`current` change. Depuis la 0.5.2, `current` est un **dossier** qui porte le lien `annotate ->
../<empreinte>/annotate` (voir « Ce qui n'est pas évident »). Il démarre le démon à la demande
(`client.ensure_daemon`, par systemd si l'unité existe) pour les commandes qui en ont besoin, jamais pour
`status`. **Chaque ouverture de session lance `annotate refresh`** (hook `SessionStart` du plugin,
2026-11-06) : le lanceur installe sa copie, et un démon `stale` est redémarré par la route de la page
(`POST /api/daemon/restart`, que seul un démon de systemd accepte). Sans lui, mesuré le 2026-11-04, la
nouvelle version attendait la première commande docpin d'une session, et « Restart daemon » relançait
l'ancienne. **La route refuse, le démon que docpin a lancé lui-même sans systemd est remplacé** (0.8.1,
le seul genre sur macOS, et sous Linux sans `annotate service` : il gardait l'ancienne version jusqu'au
redémarrage de la machine). `service.on_demand_daemon` le retrouve par le port (`/proc/net/tcp`, sinon
`lsof`) et ne nomme qu'un processus de l'utilisateur dont la commande est celle du démarrage à la demande
(`python -P -m annotate serve`) et qui n'a pas d'`INVOCATION_ID` : un `annotate serve` lancé à la main
n'est jamais arrêté, ni le démon de l'unité (même commande). SIGTERM, attente que le port se libère, puis
`start_daemon` sur `current`. La commande ne dit rien (ce qu'un hook `SessionStart` écrit entre dans le
contexte de la session), ne démarre jamais un démon qui ne tournait pas et ne fait jamais échouer le
démarrage ; une session qui attend des
notes se reconnecte (`annotate wait` réessaie toutes les 5 s). **Chaque changement publié change la version** (`pyproject.toml`, `__init__.py`,
`.claude-plugin/plugin.json`, égales par test) : une version épinglée identique n'atteint pas les installés.

**Une conversation peut passer sur l'autre machine de l'utilisateur** (2026-10-13, `sync.py`, guide
`docs/2026-10-13-synchro-entre-machines.html`). « Send » scelle le transcript (`vault.py` : gzip, puis
`openssl enc -aes-256-cbc -pbkdf2`, puis un HMAC vérifié avant tout déchiffrement) et le dépose dans le
dossier caché de l'application sur Google Drive (`gdrive.py`, portée `drive.appdata`, client OAuth de
l'utilisateur, retour du consentement sur `/` du démon, avec PKCE et un `state` à usage unique), ou dans
un dossier qu'un autre programme synchronise. Le démon de l'autre machine regarde toutes les 60 s, dépose
la conversation là où `claude --resume` la trouve (`~/.claude/projects/<chemin où tout caractère
non alphanumérique devient un tiret>/`), dans SON clone du même dépôt, retrouvé par l'URL du remote, et propose « Resume here ». Désactivée
par défaut ; **seuls les dossiers autorisés peuvent envoyer** (liste blanche : ce poste porte aussi des
dépôts d'employeur). **Pas de concurrence à gérer**, décision du 2026-10-13 : une session n'est jamais
envoyée pendant qu'on la modifie de l'autre côté, et un envoi plus récent remplace l'ancien.

L'étude qui a fixé ces choix, avec ce qui est repris de remarkable-sync et la phase 2, est
`docs/etude-reutilisation.html`.

## Commandes

```bash
uv sync                                  # environnement (aucune dépendance d'exécution)
uv run pytest -q                         # suite par défaut
ANNOTATE_PLAYWRIGHT_DIR=<dossier dont node_modules contient playwright> \
  uv run pytest -m browser -v            # l'overlay dans un vrai Chromium headless
uv run ruff check src tests tools hooks bin/annotate  # doit passer intégralement
uv run mypy                              # doit passer intégralement
uv run python tools/mutate.py            # campagne de mutation dirigée, sur une COPIE
claude plugin validate --json . > r.json && python3 tools/check_plugin_report.py r.json
claude plugin eval . --runs 1 --allow-tools Write Edit   # le skill, avec et sans plugin (payant)
claude --plugin-dir .                    # une session qui charge le clone comme plugin

uv run annotate register <chemin.html> [--session ID] [--cwd DIR]
uv run annotate wait <id>                # dans une session, EN ARRIÈRE-PLAN : rend les notes
uv run annotate list | open [<id>] | send <id> | new-session <id> | resend <id> | forget <id> [--delete]
uv run annotate sessions                 # les conversations auxquelles rattacher un document
uv run annotate attach <id> <session> [--cwd DIR] | detach <id>
uv run annotate folders [add|remove|exclude|unexclude <dossier>]   # suivis et exclus
uv run annotate rescan [--days N] [--folder D]   # rattrape les N derniers jours, retire les plus vieux
uv run annotate cleanup [--session ID|--list|--run]   # « Cleanup files », l'index d'effacement, les effacements dus
uv run annotate serve                    # le démon, au premier plan
uv run annotate service                  # écrit ~/.config/systemd/user/annotate.service
uv run annotate tray [--start|--once|--uninstall]   # pastille Windows + raccourci Démarrage
uv run annotate status                   # le démon en une ligne
uv run annotate sync [send [<session>]|poll|status]   # la synchro entre machines (send : la session courante)
```

Configuration : `~/.config/annotate/config.toml` (`port`, `claude_bin`), surchargeable par
`ANNOTATE_PORT`, `ANNOTATE_CLAUDE` ; données sous
`ANNOTATE_DATA_DIR` (défaut `~/.local/share/annotate`). `ANNOTATE_WORKSPACE` (défaut
`~/workspace`) donne le dossier suivi par défaut, tant que la liste n'a jamais été modifiée.

## Langue

**Anglais** dans tout ce qui est code : identifiants, commentaires, docstrings, noms de tests,
messages de log, libellés de l'overlay et de la pastille. **Français** pour ce fichier, les
documents de `docs/` et les messages de commit.

**Une exception, déclarée le 2026-10-06 : `README.md` et `ROADMAP.md` sont en anglais**, parce que
ce sont la vitrine d'un dépôt public. Des libellés d'interface en français seraient une autre
exception, à écrire ici avant de les écrire dans le code.

## Ce dépôt est public

Rien de ce qui appartient à un projet d'employeur n'y entre : ni nom de dépôt ou de produit, ni
chemin réel, ni nom de session, ni clé de ticket, ni hôte. Le 2026-10-06, un chemin réel de dépôt
d'employeur a été trouvé dans une docstring, un test et ce fichier ; il y avait été mis comme
exemple mesuré. Il est retiré de l'arbre, **pas de l'historique** (deux commits le portent), et
un exemple se prend désormais dans un chemin neutre (`<repo>/docs/<name>.html`). Avant d'écrire
une mesure réelle dans un test ou une docstring, la rendre anonyme.

## Signature des commits

**Aucune mention de Claude, d'une IA ou d'un co-auteur automatique** dans les messages de
commit, les descriptions de MR/PR et les commentaires de code : ni `Co-Authored-By`, ni
`Generated with`, ni emoji de robot. Cette règle prime sur les valeurs par défaut de l'outil.

## Invariants — ils sont tenus par des tests, pas par la relecture

| Invariant | Ce qui le tient |
|---|---|
| aucune dépendance d'exécution hors bibliothèque standard | `dependencies = []` dans `pyproject.toml` |
| les annotations ne vont **jamais** à côté du document (il vit dans un dépôt) | `test_annotations_never_live_next_to_the_document` |
| aucun test ne lance `claude`, `ssh`, `cmd.exe`, `powershell.exe`, `wsl.exe`, `wt.exe`, `systemctl`…, ni n'émet un vrai signal, ni ne lit les transcripts de `~/.claude` | fixtures autouse de `tests/conftest.py`, armement vérifié par `tests/test_suite_guards.py` |
| la session qui a écrit le document en dernier, si elle attend, reçoit les notes, et aucun onglet ne s'ouvre alors | `test_an_open_session_receives_only_the_unsent_notes`, `test_the_notes_reach_the_open_session_that_waits` |
| jamais de notes livrées à une attente dont le client est parti (session fermée) | `test_a_dead_client_is_never_handed_the_notes`, `test_a_wait_whose_client_left_stops_listening` |
| un double clic ne livre les notes qu'une fois | `test_a_double_click_hands_the_notes_over_once` |
| le prompt arrive à `claude` en UN argument, quoi qu'il contienne ; aucun `;` sur la ligne de `wt.exe` | `test_the_prompt_reaches_claude_as_one_argument_in_the_right_folder`, `test_the_tab_command_never_carries_a_semicolon` |
| `send` n'envoie que les annotations jamais envoyées ; le serveur fait autorité sur `sent_at` | `test_an_open_session_receives_only_the_unsent_notes`, `test_a_stale_browser_copy_cannot_unsend_a_note` |
| une annotation non envoyée dont l'ancre ne résout plus n'est jamais perdue (barre « orphelines », prompt « Anchor: lost ») ; une note envoyée sans passage ne s'affiche nulle part et reste dans le modèle ; une épingle envoyée est cachée sauf demande, et cela survit au rechargement ; aucune épingle hors de son passage : zoom fermé, défilée hors du zoom, ou page sous un zoom ouvert = cachée, `<details>` fermé = posée sur lui | `tests/browser/notes_check.mjs`, `test_a_lost_anchor_is_still_sent_with_its_quote`, `test_browser.py` |
| le parcours ne reprend rien d'antérieur à son premier passage, et ne perd rien démon arrêté | `test_nothing_older_than_the_first_pass_is_taken`, `test_the_daemon_being_down_loses_nothing` |
| l'auteur d'un document est le DERNIER appel d'outil qui le nomme avant son écriture, sous-agent compris | `test_the_writer_is_the_last_call_naming_the_file_before_it_was_written` |
| le hook n'enregistre qu'un document d'un dossier suivi, et la règle n'a qu'une copie | `test_register_for_the_hook_takes_only_a_document_of_a_tracked_folder`, `test_every_html_file_is_handed_over_and_annotate_decides` |
| un dossier ne se suit que sous `~` ; un dossier ajouté suit tout `.html`, le workspace garde sa règle `docs/` | `test_a_folder_outside_the_home_directory_or_not_absolute_is_refused`, `test_a_folder_the_user_adds_tracks_every_html_under_it` |
| rien sous un dossier exclu n'est un document, même dans un dossier suivi ou un `docs/` du workspace, pour le hook comme pour le parcours ; l'exclure passe en Unmanage ce qui est listé dessous, jamais un protégé, jamais rien à côté | `test_a_document_under_an_excluded_folder_is_never_wanted_even_in_a_tracked_one`, `test_register_for_the_hook_refuses_a_document_under_an_excluded_folder`, `test_excluding_a_folder_unmanages_the_documents_listed_under_it`, `test_excluding_a_folder_keeps_a_document_a_batch_never_takes`, `tests/browser/index_check.mjs` |
| un rescan ne prend que les N derniers jours, un à la fois, et ne ramène pas un document oublié | `test_a_catch_up_takes_the_recent_window_only`, `test_one_catch_up_at_a_time_and_the_last_one_is_reported`, `test_an_unmanaged_document_stays_out_of_a_catch_up_until_written_again` |
| à chaque passage, le démon retire un document dont le fichier a disparu, et lui seul ; jamais s'il porte des notes non envoyées, si une session l'écoute ou s'il est `delivered` ; réécrit, il revient | `test_a_document_whose_file_is_gone_leaves_the_list_at_the_next_pass`, `test_a_gone_file_is_kept_while_a_note_or_a_session_needs_it`, `test_a_gone_file_written_again_is_listed_again`, `test_the_daemon_pass_drops_the_gone_files`, mutations `gone-*` |
| un rescan retire ce qui est plus vieux que sa fenêtre (la même frontière que l'ajout), sous `--folder D` seulement sous D ; jamais un protégé (session qui écoute, `delivered`, notes non envoyées) ; un fichier manquant n'est jamais protégé et part de chaque lot, quelle que soit la fenêtre ; l'ajout d'un dossier ne retire rien | `test_a_catch_up_forgets_the_documents_older_than_its_window`, `test_a_catch_up_of_one_folder_forgets_only_under_it`, `test_a_catch_up_never_forgets_a_protected_document`, `test_a_missing_file_is_always_taken_even_with_every_protection`, `test_adding_a_folder_never_unmanages_an_older_document`, `test_a_rescan_from_the_page_keeps_the_document_a_session_waits_for` |
| la puce d'id d'une session non ouverte la reprend dans UN onglet, sans prompt : `claude --resume <id>` et rien après, sans fichier `.prompt`, dans le dossier du document listé le plus récent ; celle d'une session ouverte n'est pas un bouton ; aucun onglet pour une session ouverte, non reprenable, sans document listé ou d'id mal formé, ni sans `X-Annotate` ; un onglet impossible est une erreur HTTP avec sa raison ; le clic ne replie pas le groupe | `test_resuming_a_session_opens_one_tab_without_a_prompt_in_its_latest_document_folder`, `test_a_resume_falls_back_like_send_when_the_document_folder_is_gone`, `test_an_open_session_is_never_resumed_in_a_second_tab`, `test_a_session_this_machine_cannot_resume_gets_no_tab`, `test_a_session_no_listed_document_carries_or_a_bad_id_gets_no_tab`, `test_resuming_needs_the_client_header_and_a_local_origin`, `test_a_tab_that_cannot_open_is_an_http_error_with_its_reason`, `test_a_resume_without_a_prompt_passes_no_argument_after_the_session`, `test_open_session_without_a_prompt_runs_the_tab_end_to_end`, `tests/browser/index_check.mjs`, mutations `resume-*` |
| un document ne se rattache qu'à une conversation que `claude --resume` trouverait ; le rattachement écrit `session_id`, sans toucher au statut ni garder un worktree disparu | `test_attaching_a_document_writes_its_session_and_moves_it_to_that_group`, `test_a_session_this_machine_cannot_resume_is_refused_with_a_400`, `test_an_attach_keeps_the_status_and_never_a_deleted_worktree_folder` |
| la liste des sessions ne propose que des conversations reprenables, jamais un sous-agent, les ouvertes d'abord, bornée sans couper une session ouverte | `test_the_list_offers_only_resumable_conversations_and_never_a_subagent`, `test_open_sessions_come_first_then_the_most_recently_active`, `test_the_list_is_bounded_and_never_cuts_an_open_session` |
| une session se range sous le dépôt qui contient son dossier (sous-dossier et worktree compris), jamais sous un dépôt du home ; les sessions d'un dépôt se regroupent, les documents sans session restent à part, en dernier | `test_each_session_group_names_the_repository_it_works_in`, `test_a_repository_in_the_home_directory_holds_no_session`, `tests/browser/index_check.mjs` |
| un dépôt ou une session se replie et garde son compte ; un nouveau rendu et un rechargement le gardent replié, le dépliage ne laisse rien dans le stockage ; sans `localStorage`, le repli marche sans erreur | `tests/browser/index_check.mjs` |
| chaque groupe a son « Cleanup files » ; il ne prend que les documents montrés de ce groupe (sans session, ou de cette session), jamais un autre groupe, jamais un protégé, et n'efface rien au clic ; un fichier manquant part toujours et n'entre pas dans l'index ; le démon n'efface qu'un fichier de l'index, jamais avant 30 jours, jamais un fichier touché (date ou taille) ni ré-enregistré, au plus une fois par heure ; une entrée illisible n'est jamais effacée ; un fichier déjà disparu sort de l'index sans erreur | `tests/test_cleanup.py`, `test_cleanup_files_from_the_page_unmanages_what_it_showed_and_deletes_nothing`, `test_cleanup_files_of_a_session_never_touches_another_session`, `test_cleanup_files_from_the_page_keeps_the_document_a_session_waits_for`, `tests/browser/index_check.mjs`, et les mutations `cleanup-*` de `tools/mutate.py` |
| la copie de référence est prise à chaque envoi, jamais à côté du document ; un envoi refusé la garde, une copie impossible la retire | `test_a_send_keeps_the_document_as_it_was_as_the_reference`, `test_a_refused_send_keeps_the_previous_reference`, `test_a_reference_that_cannot_be_written_is_removed_and_said`, `test_the_reference_never_lives_next_to_the_document` |
| référence identique au fichier → rien de dessiné ; un ajout, une modification → un halo chacun, une couleur par nature, qui ne déplace rien ; rien d'autre que des épingles sur la page ; un retrait → rien dans la page, une ligne repliée du panneau, qui s'ouvre sur son texte et mène à sa place ; une PARTIE neuve (le plus haut élément qui ne tient que des blocs neufs : liste, tableau, carte) n'en porte qu'un et rien dedans n'en reçoit (classe, étape ▲ ▼, ligne du panneau, compteurs), un conteneur dont au moins deux enfants directs sont ou contiennent un titre se scindant en eux (grille de cartes) ; un élément neuf d'une liste ancienne, un bloc sous un bloc MODIFIÉ gardent le leur ; le fond propre d'un bloc marqué reste lisible sous le halo ; un changement dans un zoom fermé fait luire ce qui l'ouvre, et ▼ l'ouvre ; une section qui porte une note non envoyée ne se replie jamais, une section sans bloc n'a pas de barre ; rien ne se replie si un changement n'a pas été retrouvé ; le repli ne déplace aucune ancre | `tests/browser/changes_check.mjs` |
| hors WSL, le navigateur et l'onglet passent par les outils de la plateforme (`xdg-open`, `open`, terminal natif, ou le `terminal` de `config.toml`), jamais par ceux de Windows ; sans workspace, les `docs/` du home sont des documents, mais le home n'est jamais parcouru | `tests/test_platforms.py` |
| aucune note n'est postée à une session ouverte sur un protocole non vérifié : elles restent à envoyer, avec la raison, et jamais d'onglet ; « Resend » ne remet que le dernier lot | `test_a_session_on_an_unchecked_protocol_gets_nothing_and_the_notes_stay`, `test_resend_puts_the_last_batch_back_and_posts_it_again` |
| le plugin n'exécute jamais le code de son dossier de version ; une copie survit à la suppression de ce dossier ; trois copies gardées, jamais celle en service ; une nouvelle version rend `stale` le démon d'une copie plus ancienne ; le raccourci Démarrage de la pastille nomme un fichier simple que chaque installation rafraîchit, jamais une copie datée ni `current` | `test_the_launcher_runs_a_copy_of_the_code_outside_the_plugin_folder`, `test_the_tray_shortcut_names_a_plain_file_that_every_install_refreshes`, `test_a_copy_survives_the_plugin_folder_being_deleted`, `test_a_new_version_gets_a_copy_of_its_own_and_three_are_kept`, `test_a_daemon_running_a_copy_turns_stale_when_a_new_version_is_installed` |
| `current` ne revient jamais à une version plus basse : un lanceur de la 0.5.1 ou d'avant (code figé, rejoué tel quel depuis `tests/legacy/`) s'arrête sur « Is a directory » sans toucher `current`, le script de la pastille ni les copies ; un lanceur neuf d'une version plus basse exécute sa copie et laisse `current` ; les versions se comparent en nombres ; jamais d'élagage de la copie que `current` nomme, et l'élagage garde les versions les plus hautes avant les plus récentes (la copie qu'un ancien lanceur fait juste avant d'échouer ne chasse pas celle d'un démon pas encore redémarré) ; le démon démarré à la demande sans unité exécute `current`, comme l'unité | `test_an_older_launcher_cannot_take_current_back`, `test_the_real_older_launcher_stops_with_an_error_and_changes_nothing`, `test_while_current_was_a_link_an_older_launcher_took_it_back` (le témoin), `test_a_lower_version_runs_its_own_copy_and_leaves_current_alone`, `test_a_higher_version_takes_current_each_time`, `test_the_copy_current_names_is_never_pruned`, `test_the_copy_current_names_is_kept_even_ranked_below_copies_of_its_version`, `test_the_copies_older_launchers_leave_go_before_the_one_a_daemon_still_runs`, `test_the_on_demand_start_runs_the_copy_current_names_not_the_launchers` |
| un document écrit par un sous-agent (`agent_id` non vide dans l'entrée du hook) est enregistré comme les autres, et la réponse lui interdit de lancer `annotate wait` (la commande mourrait avec lui) et lui demande de recopier l'adresse et la commande dans son rapport ; le signal passe par la variable `ANNOTATE_SUBAGENT`, jamais par un drapeau, si bien qu'un `annotate` plus ancien que le hook enregistre toujours ; la session principale garde son texte au caractère près ; rien n'est dit, dans les deux cas, si une session écoute déjà | `test_a_subagent_write_is_said_to_annotate_through_the_environment`, `test_a_main_session_write_says_nothing_of_a_subagent`, `test_an_older_annotate_still_registers_a_subagents_document`, `test_a_subagent_is_told_not_to_wait_but_to_report_the_command`, `test_the_main_session_is_told_to_wait_in_the_very_words_of_before`, `test_nothing_is_said_while_a_session_listens_even_to_a_subagent`, mutations `subagent-*`, `main-session-told-to-report` |
| la consigne nomme `annotate` sans chemin seulement quand il est sur le PATH de la session (hook de plugin, ou PATH) ; un dossier `annotate/` du projet ne remplace pas le paquet | `test_the_plugin_hook_tells_the_session_to_run_annotate_by_name`, `test_a_launcher_off_the_path_is_called_back_by_its_own_path`, `test_a_project_folder_named_annotate_cannot_stand_in_for_the_package` |
| le démarrage à la demande ne vise que les commandes qui en ont besoin, et ne lance jamais un second démon | `test_the_launcher_starts_the_daemon_only_for_commands_that_need_it`, `test_a_running_daemon_is_never_started_twice` |
| les manifestes portent la version du paquet ; Claude Code valide la marketplace sans autre avertissement que ce `CLAUDE.md` | `test_every_manifest_carries_the_package_version`, job `plugin` de la CI |
| `annotate is-document` répond comme la règle des dossiers, pour un `.html` et pour un `.md` (jugé comme son jumeau HTML) : le contrôle d'eli, qui a repris celui de visual-first le 2026-10-23, s'y fie | `test_is_document_answers_as_the_folders_rule_for_html_and_markdown`, `test_register_for_the_hook_refuses_a_document_under_an_excluded_folder` |
| la synchro : rien ne part d'un dossier non autorisé ; une machine ne reçoit jamais son propre envoi ; un fichier illisible (phrase secrète fausse, abîmé) est signalé une fois et jamais retéléchargé, un stockage injoignable est réessayé ; un envoi remplace les anciens ; la page ne voit aucun secret et le fichier de réglages est en 0600 ; le stockage ne contient jamais un transcript lisible | `tests/test_sync.py` |
| la conversation reçue va dans le clone de CETTE machine : là où l'utilisateur l'a déjà déposée, sinon un dépôt où une conversation locale a tourné (jamais un transcript reçu, dont le dossier est celui de l'autre machine), sinon le workspace | `test_a_received_transcript_is_no_evidence_of_where_a_clone_lives`, `test_a_conversation_without_a_known_clone_waits_for_its_folder` |
| le panneau part replié en pastille, qui garde les notes à envoyer, la note perdue, les changements et leur navigation, « Reload » ; ouvert ou replié, il le reste au rechargement, sur tout document ; il tient à 390 px dans les deux états | `tests/browser/overlay_check.mjs`, `changes_check.mjs`, mutations `panel-*`, `pill-*` |
| une ouverture de session installe la version du plugin et ne redémarre qu'un démon `stale` ; sans rien écrire, sans démarrer de démon qui ne tournait pas, sans échouer ; le démon lancé à la demande sans systemd est arrêté (SIGTERM) et relancé sur la nouvelle version, jamais un démon lancé à la main ni celui de l'unité | `test_each_session_start_installs_this_version_and_refreshes_the_daemon`, `test_refresh_restarts_only_a_stale_daemon_and_says_nothing`, `test_refresh_never_starts_a_daemon_nor_fails_a_session_start`, `test_a_session_start_replaces_the_daemon_docpin_started_without_systemd`, `test_a_session_start_never_stops_a_daemon_started_by_hand`, `test_only_a_listener_with_the_on_demand_command_outside_systemd_is_named`, mutations `refresh-*` |
| une page remet un texte à sa session par `window.docpin.send` : la session reçoit le titre, le chemin, la provenance (le script de la page, au clic de l'utilisateur, à traiter selon les instructions du projet pour ce document, pas une consigne de l'utilisateur), le texte mot pour mot entre deux lignes repères, puis la relance d'`annotate wait` ; jamais la consigne des notes | `test_a_page_message_reaches_the_waiting_session_word_for_word`, `test_a_page_message_is_posted_word_for_word_to_the_open_session`, `test_a_page_message_through_the_daemon_reaches_the_held_wait`, mutations `message-notes-instruction`, `message-text-altered` |
| un message ne crée aucune annotation, n'en marque aucune comme envoyée et ne touche ni le statut, ni `sent_at`, ni la référence : « Resend » renvoie toujours le dernier lot de notes ; un envoi qui échoue ne note rien et rejette la promesse avec la raison | `test_a_page_message_leaves_the_notes_and_resend_alone`, `test_a_page_message_no_tab_can_take_is_an_error_and_nothing_is_noted`, `test_a_page_message_no_session_can_take_is_an_error_with_its_reason`, mutations `message-marks-sent`, `message-failure-noted`, `message-js-resolves-failure` |
| un double clic remet un message une fois : le verrou du `Sender`, et le même texte pour le même document dans les `REPEAT_WINDOW` = 2 s qui suivent sa remise reçoit le résultat de la première ; un autre texte part aussitôt, le même après la fenêtre ; un échec ne compte pas comme remise | `test_a_double_click_hands_a_page_message_over_once`, `test_a_page_message_no_tab_can_take_is_an_error_and_nothing_is_noted`, mutations `message-lock`, `message-repeats` |
| un message vide (blancs compris), de plus de `MESSAGE_MAX` = 20 000 caractères, qui n'est pas une chaîne ou porte un NUL est refusé en 400 avec la raison ; sans `X-Annotate` ou d'un `Origin` étranger, en 403 | `test_an_empty_too_long_or_non_text_page_message_is_refused`, `test_a_page_message_needs_the_client_header_a_local_origin_and_a_real_text`, mutations `message-empty-accepted`, `message-too-long-accepted`, `control-unguarded` |
| une attente dont le client est parti ne reçoit jamais un message ; une session ouverte sur un protocole non vérifié ne reçoit rien et l'erreur le dit ; jamais d'onglet pour une session ouverte | `test_a_page_message_never_reaches_a_waiter_whose_client_left`, `test_a_page_message_to_a_session_on_an_unchecked_protocol_gets_nothing_and_no_tab`, mutations `listener-dead`, `inbox-unchecked-protocol`, `message-tab-for-open-session` |
| dans un vrai navigateur : `docpin:ready` arrive une fois, `window.docpin.send` existe alors ; un clic remet le texte exact à une attente et la promesse se résout avec `message` ; un refus la rejette avec la raison ; hors de docpin, pas de `window.docpin` | `tests/browser/message_check.mjs`, `test_a_page_hands_a_text_to_its_session_in_a_real_browser`, mutations `message-no-ready`, `message-js-alters-text`, `message-js-resolves-failure` |
| le menu de la pastille ne propose que « Restart daemon » (`systemctl --user restart`) ; son script n'appelle aucune route par document ni le rescan, seulement `GET /api/docs` pour la couleur et l'info-bulle | `test_the_tray_menu_offers_only_restart_daemon` |
| un document écrit hors du hook (Bash) passe à la session qui l'a réécrit en dernier, par le parcours ; une date égale à `seen_mtime` (écriture du hook) ne bouge pas ; un écrivain introuvable ne touche pas à l'entrée | `test_a_document_rewritten_in_another_session_is_handed_to_that_session`, `test_a_document_nobody_names_keeps_the_session_it_has`, `test_a_document_the_hook_just_wrote_keeps_the_hook_session`, `test_a_document_follows_its_last_writer_across_three_passes`, `test_a_registration_records_the_date_the_file_had_when_it_was_read`, mutations `reattribute-skipped`, `reattribute-hook-write`, `reattribute-clears-session` |
| les notes et les messages de page vont à l'attente de la session qui a écrit le document en dernier (ou d'une session inconnue) ; une attente d'une autre session n'est ni servie ni comptée et reste en place ; le hook ne se tait que devant une attente qui peut prendre ses notes | `test_a_waiter_of_the_session_that_wrote_the_document_takes_the_notes`, `test_a_session_waiting_alone_is_not_handed_the_notes_of_another_session`, `test_a_waiter_of_unknown_session_takes_the_notes_of_any_session`, `test_listening_for_a_session_counts_only_the_waiters_that_may_take_its_notes`, `test_a_document_last_written_by_another_session_is_not_handed_to_its_waiter`, `test_a_page_message_is_not_handed_to_the_waiter_of_another_session`, `test_with_two_waiters_the_notes_go_to_the_session_that_wrote_the_document_last`, `test_a_document_rewritten_by_another_session_asks_that_session_to_wait`, `test_a_listening_answer_for_a_session_counts_only_the_waiters_that_may_take_its_notes`, mutations `deliver-any-session`, `hook-silenced-by-another-session` |
| `/docs/<id>/files/` ne sert rien hors du dossier du document | `test_relative_files_are_served_and_nothing_outside_the_folder` |
| aucune valeur de déploiement en dur (home, distribution, IP, port hors `config.DEFAULT_PORT`) | `test_no_deployment_value_is_written_in_the_code`, avec son témoin |
| « Cleanup session » n'efface que les fichiers des documents de CETTE session et sa conversation ; un document d'une autre session et sa conversation restent ; un id mal formé (joker, `../`, vide) ou une session sans rien à effacer est refusé sans rien toucher ; le geste suivant de la même session ne trouve rien | `test_cleanup_session_deletes_its_files_and_conversation_and_nothing_of_another`, `test_cleanup_session_refuses_a_malformed_id_and_touches_nothing`, `test_cleanup_session_of_nothing_is_refused_and_touches_nothing`, `test_the_next_cleanup_of_the_same_session_finds_nothing`, mutation `session-cleanup-any-session` |
| « Cleanup session » refuse une session ouverte en 409 avant de toucher à ses fichiers comme à sa conversation, dans la fonction comme dans la route | `test_cleanup_session_refuses_an_open_session_and_touches_nothing`, `test_the_cleanup_route_refuses_an_open_session_and_touches_nothing`, `test_remove_history_refuses_an_open_session_and_removes_nothing`, mutation `session-cleanup-open` |
| « Cleanup session » retire la conversation : transcript, dossier voisin, `file-history` et `session-env` ; un lien symbolique de l'historique est retiré sans être suivi, sa cible reste | `test_history_paths_lists_what_a_conversation_leaves_and_no_other`, `test_cleanup_session_deletes_its_files_and_conversation_and_nothing_of_another`, `test_a_symbolic_link_in_the_history_is_unlinked_and_its_target_kept`, mutations `session-cleanup-keeps-history`, `history-follows-symlink` |
| « Rename » écrit la ligne `custom-title` en forme compacte, à la fin du transcript, avec un saut de ligne d'abord si le transcript n'en a pas ; le titre se relit tel quel et la liste l'affiche | `test_rename_appends_the_line_claude_code_writes_and_title_reads_it_back`, `test_rename_starts_its_line_when_the_transcript_lacks_a_final_newline`, `test_the_rename_title_wins_and_the_latest_title_is_read_incrementally`, `test_the_rename_route_sets_the_title_the_listing_shows`, mutation `rename-format` |
| « Rename » refuse une session ouverte (409) et une session sans transcript ici (404), un titre vide, trop long, avec un caractère de contrôle ou non textuel (400), et ne modifie aucun octet ; un titre valide est rogné de ses espaces de bord et garde ses 200 caractères | `test_rename_refuses_an_open_session_and_a_session_with_no_transcript`, `test_rename_refuses_a_title_it_cannot_write_and_changes_no_byte`, `test_rename_refuses_a_malformed_id_and_changes_no_byte`, `test_a_rename_the_daemon_refuses_says_why_and_changes_no_byte`, `test_the_title_is_stripped_and_two_hundred_characters_are_still_kept`, mutation `rename-open` |
| la date d'un groupe est la plus récente des dates de ses transcripts, dans n'importe quel dossier de projet ; un id mal formé ou une session sans transcript ici n'a pas de date | `test_last_active_is_the_latest_transcript_of_the_session_in_any_folder`, `test_last_active_is_none_without_a_transcript_or_for_a_malformed_id`, `test_each_session_carries_its_title_starting_folder_and_last_activity`, `test_each_session_group_says_when_its_conversation_was_last_written`, mutation `last-active-oldest`, `tests/browser/index_check.mjs` |
| une session ouverte n'a ni « Cleanup session » ni « Rename », seulement, à leur place, la ligne « Close it to clean it up or rename it », sur une ligne et dans l'en-tête jusqu'à 390 px ; « Rename » n'apparaît que pour une session reprenable, et la liste dit si chaque session l'est | `tests/browser/index_check.mjs`, `test_the_listing_says_whether_each_session_can_be_resumed` |
| l'en-tête d'un groupe de session, ouverte ou fermée, n'est pas plus haut qu'en 0.12.0 à 1500, 1200, 955 et 720 px : « last used » sur la ligne du kicker, « Cleanup session », « Rename » ou la ligne d'une session ouverte à droite des puces, « Cleanup files » et le repli seuls à côté du titre ; la référence est le même en-tête mesuré sans ces ajouts, avec un titre long | `tests/browser/index_check.mjs` |
| glisser un document sur le groupe d'une autre session le rattache à elle, sur le groupe des documents sans session l'en sort ; un groupe dont la session n'est pas reprenable ne prend pas le dépôt (ni surbrillance, ni envoi) ; un glisser parti d'un bouton ou d'un lien ne déplace rien | `tests/browser/index_check.mjs`, lancé par `test_the_index_page_offers_every_tray_control` (`tests/test_browser.py`), `test_attaching_a_document_writes_its_session_and_moves_it_to_that_group`, `test_a_session_this_machine_cannot_resume_is_refused_with_a_400` |

Les propriétés centrales sont éprouvées par `tools/mutate.py`, qui casse chacune sur une
copie du dépôt et exige que la suite tombe. Chaque ancre doit se trouver une fois exactement : la
campagne le vérifie avant de commencer, et `tests/test_mutate.py` à chaque `pytest -q` (une ancre
périmée depuis la 0.4.0 arrêtait la campagne après une heure, le 2026-10-14).

## Ce qui n'est pas évident, et qui a coûté

- **L'unité systemd lance `.venv/bin/annotate serve` directement, jamais `uv run`** : sous
  systemd, `uv run` retransmet le SIGTERM que systemd envoie déjà à tout le groupe (mesuré dans
  remarkable-sync le 2026-09-15 : un arrêt sur trois finissait en 143 ou en SIGKILL).
- **Le serveur injecte un `<base href="/docs/<id>/files/">`** pour que les images relatives se
  chargent. Effet de bord : un lien `href="#section"` quitterait la page ; l'overlay intercepte
  les liens de fragment et pose `location.hash` lui-même.
- **Les URL données à Windows sont en `127.0.0.1`, jamais `localhost`** : avec
  `networkingMode=mirrored`, Windows essaie `localhost` en `::1` d'abord, et une socket liée à
  `127.0.0.1` dans WSL ne le reçoit pas. Mesuré le 2026-10-05 : 22 ms contre un délai expiré.
- **Toute requête qui modifie exige l'en-tête `X-Annotate`** et refuse un `Origin` étranger :
  une page web quelconque peut viser `localhost`, et `send` lance une session autorisée à
  éditer des fichiers. Le `Host` doit nommer localhost (rebinding DNS).
- **Les épingles sont mises à jour en place, jamais recréées** : les recréer à chaque
  redimensionnement faisait disparaître l'élément survolé (surlignage collé) et rendait le test
  navigateur rouge deux fois sur huit.
- **Plus aucune session en arrière-plan, et c'est une mesure.** Le premier envoi réel
  (2026-10-05) reprenait la session par `claude -p`, sans écran : 2 min 45 s, 1,71 $, l'étude
  corrigée et commitée, et rien de visible pour l'utilisateur qui attendait devant la session
  ouverte. L'envoi va désormais à la session qui attend (`annotate wait`), sinon dans un
  **onglet** Windows Terminal qui la reprend. Un onglet et non une fenêtre : `launchMode:
  fullscreen` ne vaut que pour les fenêtres neuves (remarkable-sync, 2026-09-17).
- **Une session ouverte ne reçoit jamais un onglet de plus** (2026-10-06 : « ça m'a ouvert un
  onglet avec ma session en double »). Le démon lit `~/.claude/sessions/<pid>.json` (le registre
  de `claude agents --json`) et poste dans la boîte de réception de la session (`inbox.py`).
  Le format de la ligne **n'est pas documenté** : capturé le 2026-10-06 sur un vrai
  `SendMessage`, figé par `tests/test_inbox.py`. Le démon ne revendique **aucun** `from-mode` :
  une session en `bypassPermissions` retient donc le message derrière un dialogue d'approbation,
  décision de l'utilisateur (« dialogue à chaque envoi »). Si la boîte refuse, les notes restent
  à envoyer, sans onglet. **Si elle accepte la ligne et que Claude Code l'ignore** (format changé
  par une mise à jour), le démon ne peut pas le voir : les notes comptent comme livrées et
  n'arrivent nulle part (reproduit le 2026-10-12, figé par
  `test_an_inbox_that_takes_the_line_and_ignores_it_counts_as_delivered`). Deux parades, codées le
  même jour : le démon ne poste qu'à une session dont le `peerProtocol` est un protocole sous lequel
  le format a été capturé sur un vrai `SendMessage` (2.1.289 le 2026-10-06, 2.1.296 le 2026-10-12,
  protocole 1 les deux fois) — le protocole et non la version, qui a changé sept fois en six jours ;
  et « Resend » (`annotate resend`, `Sender.resend`) remet le dernier lot à envoyer et le renvoie.
- **`wt.exe` coupe sa ligne de commande au `;`** (mesuré le 2026-10-05 : un `bash -c 'a; b'`
  n'a exécuté que la première moitié). L'onglet lance donc un script écrit sous le dossier de
  données, et le prompt passe par un fichier, jamais par la ligne de commande.
- **Le démon tourne sous systemd sans `WSL_DISTRO_NAME` ni le dossier de `wt.exe`** :
  la distribution est lue sur `wslpath -w /`, et `annotate service` met `WindowsApps` dans
  le `PATH` de l'unité (la regénérer après mise à jour).
- **`annotate` n'est pas sur le PATH des sessions** : la consigne donnée par le hook et le
  prompt portent le chemin absolu de l'entrée du virtualenv (`config.annotate_command`).
- **Un envoi qui échoue est défait, pas rejoué** : les notes ne sont marquées envoyées
  qu'une fois une session en main ; un onglet qui ne s'ouvre pas les laisse envoyables, avec
  la raison dans `last_error`. C'est l'utilisateur qui reclique.
- **Un témoin de garde doit rester inoffensif quand la garde est désarmée** : c'est exactement
  ce que fait la mutation. Le premier `test_suite_guards.py` appelait le vrai `explorer.exe` ;
  la campagne du 2026-10-05 l'a lancé pour de bon. Les témoins sont désormais des exécutables
  inertes qui portent le nom interdit.
- **La session qui répond suit les règles globales de l'utilisateur** : elle commite, et
  pousse s'il y a un remote — y compris dans un dépôt d'équipe.
- **La page se lit sur le disque à chaque requête, le Python du démon une seule fois** : après une
  mise à jour, une page neuve parle à un démon ancien. Mesuré le 2026-10-09 : le regroupement par
  dépôt, commité, dessinait de faux « Folder » parce que le démon, lancé la veille, n'envoyait aucun
  dépôt. Le démon compare désormais l'empreinte de ses `.py` à celle du démarrage (`stale` dans
  `/api/docs`) ; la page affiche alors un bandeau « Restart daemon », traite un démon qui ne dit pas
  `stale` comme périmé, et se rabat sur une liste à plat plutôt que d'inventer des groupes.
  `test_a_daemon_says_when_its_code_changed_on_disk_since_it_started`, `index_check.mjs`.
- **La page ne reçoit que des classes et `<annotate-fold>`, jamais un `div` ou un `p`** : les épingles
  s'ancrent en `nth-of-type`, qui ne compte que les frères de même balise. Un `p` inséré pour replier
  décalait l'ancre de la note suivante (mutation `fold-shifts-anchors`). Ce qui n'est pas une
  classe vit dans le panneau de l'overlay.
- **La barre s'affiche avant la fin de la comparaison** : son texte ne dit rien de l'état des
  changements. Le test du témoin lisait la page trop tôt et passait sans rien voir (mutation
  `witness-draws` survivante, 2026-10-12) ; l'overlay publie désormais `data-changes` sur
  `annotate-root` (`pending`, `none`, `shown`, `error`), et c'est là qu'on attend.
- **Une partie neuve ne porte qu'une marque** (2026-10-14, « c'est moche et trop chargé » : treize NEW sur une
  section de trois cartes, l'un sur l'autre). Un bloc neuf monte au plus haut élément qui ne tient que des blocs
  neufs (liste, tableau, `<article>`) ; **un conteneur se scinde en ses enfants directs quand au moins deux d'entre
  eux sont ou contiennent un titre `h1`–`h6`** (grille de cartes, page). Le halo est une ombre : le fond d'un bloc
  marqué (une pastille numérotée) reste dessous, lisible.
- **Un `box-shadow … !important` fige une animation** : dans la cascade, une déclaration `!important`
  passe avant les animations. Le halo n'en porte donc pas (une animation l'emporte déjà sur une ombre
  normale du document), sauf sous `prefers-reduced-motion`, où il ne s'anime pas.
- **Le contenu d'un `<details>` fermé a une boîte** dans Chromium (`content-visibility: hidden`) :
  `getBoundingClientRect` y rend une position, sous la ligne de résumé. Il faut donc chercher le
  `<details>` fermé **avant** de mesurer l'ancre, pas seulement quand elle mesure zéro. Le contrôle
  de défilement part du même `<details>` : un tableau à défilement propre, dedans, a une boîte plus bas
  que le résumé, et cachait l'épingle (2026-11-04, 5 notes sur 6 d'un vrai document).
- **L'overlay passe au-dessus de tout zoom** (`z-index` maximal, zooms ouverts par `show()`) : une
  épingle de la page sous un zoom ouvert flotterait sur son texte, et une épingle défilée hors de la
  boîte du zoom déborderait sur le fond. `behindZoom` et `scrolledOut` les cachent.
- **Le `bin/` d'un plugin est sur le PATH de l'outil Bash, pas sur celui d'un hook d'un autre plugin**
  (mesuré le 2026-10-12, sessions de test dans un home vide) : le contrôle de visual-first (passé dans eli le
  2026-10-23) ne trouvait pas `annotate` et retombait sans bruit sur la règle `docs/`. Il passe désormais par la copie stable
  (`runtime/current`), dont l'emplacement ne dépend d'aucun plugin. Les variables `CLAUDE_PLUGIN_*`
  n'arrivent pas non plus aux commandes de l'outil Bash : `bin/annotate` trouve tout par son propre
  chemin. Et `--plugin-dir` sur un plugin installé le remplace pour la session, sans doubler ses hooks.
- **Une consigne `annotate wait` sans chemin casse un montage par clone** : le hook de la config
  synchronisée passe par `bin/annotate`, mais sans plugin ce `bin/` n'est pas sur le PATH des sessions.
  Attrapé avant de servir ; le lanceur ne se nomme par son nom que si `CLAUDE_PLUGIN_ROOT` est posé ou
  si le `annotate` du PATH est lui-même.
- **Windows ne traverse pas un lien symbolique de WSL** (mesuré le 2026-10-12) : par `\\wsl.localhost`,
  `runtime/current` est un point d'analyse que `Test-Path` voit et où rien ne se lit, et `wslpath -w`
  résout le lien, si bien qu'un chemin passé par `current` devient la copie datée. La 0.3.4 avait ce
  défaut, invisible au test parce que le double de `windows_path` ne résolvait rien. Le raccourci
  Démarrage vise donc `runtime/tray.ps1`, un fichier simple que chaque installation rafraîchit.
- **Le lanceur d'une version plus ancienne reste sur le PATH des sessions ouvertes avant la mise à
  jour, et il ramenait `current` en arrière** (mesuré trois fois les 19 et 20 octobre). Claude Code garde
  14 jours les anciennes versions ; une session ouverte avant une mise à jour, et ses sous-agents, ont
  encore le `bin/annotate` de l'ancienne sur leur PATH. Un simple `annotate status` y recopiait son code
  et repointait `current` : le démon neuf passait `stale`, et le redémarrage suivant de l'unité
  (`PYTHONPATH=runtime/current`) relançait l'ancienne version. Ce code-là est figé, on ne peut pas le
  corriger : il remplace `current` par `os.replace` d'un nouveau lien, et `rename(2)` refuse de mettre un
  lien à la place d'un dossier (EISDIR). Depuis la 0.5.2, `current` est donc un dossier (le lien
  `annotate` à l'intérieur, remplacé atomiquement, et un `README.txt` qui dit pourquoi) : un lanceur
  0.3.3 à 0.5.1 s'arrête sur « error: cannot install the code under …: Is a directory » **avant** de
  toucher `current`, `tray.ps1` ou les copies, et ce que la session ouverte avant la mise à jour doit
  faire, c'est redémarrer. L'unité n'a pas changé. À partir de la 0.5.2, un lanceur neuf ne pointe jamais
  `current` vers une version plus basse que celle qu'il nomme (nombres, pas dates : 0.10.0 > 0.9.0 ; une
  version égale passe, pour un clone chargé en place), sous un verrou borné (`runtime/.lock`). Le point
  faible restant : un dossier `current` supprimé à la main laisse un ancien lanceur refaire son lien,
  jusqu'au prochain lanceur neuf. Revenir volontairement à une version ≤ 0.5.1 demande de supprimer ce
  dossier.
- **Un transcript reçu commence dans le dossier de l'AUTRE machine** (2026-10-13, attrapé par le test de
  l'aller-retour à trois trajets). `claude.cwd_of` lit le premier `cwd` : pour une session venue d'ailleurs,
  c'est un chemin de l'autre poste, qui peut exister ici (même nom d'utilisateur, même arborescence) et
  désigner un autre clone ou rien du tout. La recherche du clone écarte donc les sessions reçues, et passe
  d'abord par l'endroit où l'utilisateur a déjà déposé la session.
- **Le home n'est jamais parcouru** : mesuré le 2026-10-12, un passage sur le home d'un poste de
  développeur prend 33,6 s, contre 0,3 s pour le workspace, et le démon passe toutes les 30 s. Sans
  workspace, le dossier par défaut est donc le home en `scan: false` : le hook y prend les `docs/`,
  le parcours l'ignore (mutation `home-walked`).
- **Un sous-agent ne lance pas `annotate wait`** (0.9.5) : les hooks tournent aussi dans les sous-agents,
  avec le `session_id` de la session parente, plus `agent_id` et `agent_type`. Une commande d'arrière-plan
  meurt avec le sous-agent qui l'a lancée : les notes ne revenaient à personne, et tant qu'elle vivait le
  document passait pour écouté, ce qui faisait taire la consigne pour la session qui parle à l'utilisateur.
  Le hook le dit à `annotate register --hook` par `ANNOTATE_SUBAGENT` : le lanceur exécute
  `runtime/current`, qui peut être plus ancien que le hook, et un drapeau inconnu ferait échouer argparse,
  l'enregistrement disparaissant sans bruit.
- **Le verrou du `Sender` ne suffit pas à un double clic sur un message de page** (0.10.0). Les notes
  portent leur état : le second clic les trouve envoyées. Un message n'en porte aucun : la seconde
  requête, servie après la première, trouve l'attente déjà prise et part en onglet, ou dans la boîte
  de réception, avec le même texte (mutation `message-repeats` : verrou en place, le second clic
  ouvre un onglet). Le même texte pour le même document dans les 2 s qui suivent sa remise est donc
  le second clic d'un double clic : il reçoit le résultat du premier, sans rien remettre.
- **Un glisser de Playwright perd le `dragover` des derniers pas d'un mouvement** : Chromium ne le remet à la page qu'au mouvement suivant (mesuré le 2026-12-15 : l'en-tête raccourci de la 0.13.1, le chemin entier au-dessus du groupe cible était perdu, et le test du glisser ne voyait plus de surbrillance). `holdOver` d'`index_check.mjs` tient donc la souris comme une main : il la bouge d'un pixel jusqu'à ce que le groupe visé ait reçu un `dragover`.
- **Une correction après livraison vaut réponse** : le hook ré-enregistre le document à chaque
  écriture, et `registry.register` fait alors passer `delivered` à `answered`. La barre du
  navigateur compare de son côté la date du fichier et propose « Reload ».

## Phase 2 — étudiée, pas codée

La liste à jour de ce qui vient, de ce qui est reporté et de ce qui est refusé est `ROADMAP.md` ;
cette section en garde le raisonnement.

Surligner, entourer, barrer à la souris et y attacher une note (sélection `Range` + CSS Custom
Highlight API ; rectangle sur un `<canvas>` superposé ; même ancrage). Pas d'extension Chrome :
l'overlay injecté par le démon couvre le besoin sans installation ; une extension ne redevient
utile que pour annoter des pages que le démon ne sert pas. Détail dans
`docs/etude-reutilisation.html`.
