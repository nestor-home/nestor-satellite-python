## nestor-satellite : ce qu'un satellite dit aux gens pendant l'appairage et la connexion.

# Le code de l'appareil, à l'écran à côté du code lui-même.
device-code-shown = Saisissez ce code dans Nestor pour appairer cet appareil.
# Le code de l'appareil, dans le journal.
device-code-logged = Code d'appairage { $code } : saisissez-le dans Nestor pour appairer cet appareil.
# Le code de l'appareil, à voix haute : $digits sont lus un par un. La voix fournie joue un extrait
# enregistré pour chaque texte entre les chiffres (scripts/voice.py) : le relancer après une modification.
device-code-spoken = Code d'appairage : { $digits }. Je répète : { $digits }.
core-unreachable-spoken = Je n'arrive pas à joindre Nestor pour le moment.
# Un appareil sans écran ni voix.
device-code-headless = Cet appareil n'a ni écran ni voix : pour l'appairer, ajoutez-le dans Nestor avec un code d'enrôlement et renseignez NESTOR_PAIRING_URI.
device-code-expired = Le code d'appairage a expiré : demande d'un nouveau code.

enrollment-refused = { $reason ->
    [expired] Ce code d'enrôlement a expiré.
    [used] Ce code d'enrôlement a déjà servi.
    [cancelled] Ce code d'enrôlement a été annulé.
   *[unknown] Ce code d'enrôlement n'est pas valide.
}
enrollment-invalid = Ce n'est pas un code d'enrôlement.
enrollment-misconfigured = { $source } n'est ni un URI d'appairage ni un code d'enrôlement.
enrollment-not-pending = Cet appareil était déjà appairé avec son code : le code d'enrôlement n'a pas servi.
enrollment-accepted = Code d'enrôlement accepté.
camera-failed = La caméra est indisponible ({ $error }) : appairez cet appareil autrement.

paired = Appairé avec Nestor.
pairing-rate-limited = Trop de tentatives : nouvel essai dans { $seconds } s.
pairing-busy = Trop d'appareils attendent d'être appairés : nouvel essai dans { $seconds } s.
protocol-unsupported = Nestor ne parle pas la version du protocole de cet appareil : mettez à jour l'appareil ou Nestor.
pairing-rejected = Nestor a rejeté la demande d'appairage ({ $detail }) : mettez à jour cet appareil.
pairing-not-found = Pas de service d'appairage Nestor à { $core } : vérifiez l'adresse et que Nestor est à jour.
no-core = L'adresse de Nestor manque : indiquez-la, ou un URI d'appairage (NESTOR_PAIRING_URI).

token-refused = Nestor ne connaît plus cet appareil : nouvel appairage.
link-failed = La liaison avec Nestor a échoué ({ $error }) : nouvel essai dans { $seconds } s.
link-closed = Nestor a fermé la liaison : reconnexion dans { $seconds } s.
link-off-contract = Nestor a refusé le salut de cet appareil : nouvel essai dans { $seconds } s.
link-replaced = Une autre connexion de cet appareil à Nestor a pris le relais : celle-ci s'arrête.
audio-failed = L'audio avec Nestor a échoué ({ $error }) : nouvel essai dans { $seconds } s.
link-insecure = Nestor ne laisse pas cet appareil filmer sur une connexion non chiffrée : joignez Nestor en https.
media-refused = Nestor a demandé une caméra ou un appel que cet appareil n'a pas le droit ou pas les moyens de donner : refusé.
media-failed = Une session avec Nestor a échoué ({ $error }).
media-timed-out = La session a atteint sa limite de { $seconds } s : terminée.
text-not-sent = Pas de liaison avec Nestor : le texte n'a pas été envoyé.
text-not-allowed = Nestor n'a pas autorisé la saisie de texte sur cet appareil.
text-too-long = Trop long pour être envoyé : { $max } caractères au plus.
microphone-failed = Le micro a échoué ({ $error }) : nouvel essai dans { $seconds } s.
no-trigger = Rien ne réveille cet appareil : son micro ne part vers Nestor que juste après une question posée à voix haute par Nestor. Installez l'extra wake pour entendre le mot du foyer (pip install 'nestor-satellite[wake]') ou appuyez sur Entrée pour parler (--enter-to-talk).
waking = { $state ->
    [awake] J'écoute.
   *[asleep] Endormi.
}
tool-failed = L'outil { $name } a échoué : { $error }
volume-not-kept = Le volume n'a pas pu être gardé pour le prochain démarrage ({ $error }).
core-unreachable = Réveillé, mais Nestor est injoignable : retour au sommeil.
wake-not-allowed = Réveillé, mais Nestor ne prend pas le micro de cet appareil : retour au sommeil.
wake-in-call = Pas réveillé : un appel a le micro.
wake-model-failed = Le modèle du mot de réveil est inutilisable ({ $error }) : le mot est guetté par mots-clés.
wake-word-failed = Cet appareil ne peut pas guetter « { $word } » ({ $error }) : il ne se réveille que par une action.
