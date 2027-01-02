#include "player.h"
#include "api.h"
#include <QJSEngine>
#include <QJsonDocument>
#include <QQmlEngine>
#include <QRegularExpression>
#include <QUrl>
#include <QtDebug>
#include <QSocketNotifier>
#include <cmath>
#ifdef Q_OS_LINUX
#include <fcntl.h>
#include <unistd.h>
#endif

// Senza uno `status` riuscito da tanto cosi', "in riproduzione" non vale piu':
// Lyrion spento o bloccato, il player sparito. Piu' dei 8 s di attesa di una
// richiesta, perche' una risposta lenta ma buona non faccia sfarfallare.
static const qint64 kStatusStaleMs = 10000;
// Un play chiesto da qui resta acceso (ottimista) al massimo tanto, se nessuno
// `status` partito DOPO il comando lo conferma.
static const qint64 kPlayConfirmMs = 5000;
// /api/sources: di rado di suo (ogni giro rilegge le preferenze di Lyrion),
// ogni 2 s per qualche secondo quando cambia la tabella dei mount — e' li'
// che una chiavetta adottata compare. Senza quell'avviso, una via di mezzo.
static const qint64 kUsbPollMs = 30000, kUsbPollNoWatchMs = 12000, kUsbBurstMs = 10000, kUsbBurstEveryMs = 2000;

Player::Player(QObject *parent) : QObject(parent) {
    m_clock.start();
    m_tick.setInterval(100);
    connect(&m_tick, &QTimer::timeout, this, [this]() {
        qint64 now = m_clock.elapsed();
        if (!m_connected && now - m_lastStatus >= 2000) { m_lastStatus = now; findPlayer(); }
        else if (m_connected && !m_statusInFlight && (m_wantNow || now - m_lastStatus >= 1000)) { m_wantNow = false; m_lastStatus = now; pollStatus(); }
        // Mentre non si è connessi, si chiede all'api_server PERCHÉ (server giù,
        // player migrato, player non partito) per dare un messaggio chiaro
        // nell'overlay invece dello spinner infinito. Appena connessi, i flag
        // della diagnostica si azzerano.
        if (!m_connected && now - m_lastOwnStatus >= 4000) { m_lastOwnStatus = now; pollOwnStatus(); }
        if (m_connected && (m_ownPlayerMissing || !m_serverReachable || m_playerProcessDown)) {
            m_serverReachable = true; m_ownPlayerMissing = false; m_playerProcessDown = false;
            m_missingSince = 0;
            emit linkDiagChanged();
        }
        // #99: on a stand-in player, keep looking for our own one until it is
        // there; and re-read our name while it is unknown or has changed
        if (m_connected && m_playerProvisional && now - m_lastFind >= 3000) findPlayer();
        if ((m_localName.isEmpty() || m_playerProvisional) && now - m_lastNameFetch >= 5000) fetchLocalName();
        if (m_connected && now - m_lastPrefs >= 5000) { m_lastPrefs = now; pollPrefs(); }
        // Roon: every second while its zone is on screen, slower otherwise
        if (!m_roonInFlight && (now - m_lastRoon >= (m_roon ? 1000 : 2000) || (m_roon && m_wantNow))) { m_lastRoon = now; pollRoon(); }
        if (now - m_lastSettings >= 5000) { m_lastSettings = now; pollSettings(); }
        const qint64 usbEvery = now < m_usbBurstUntil ? kUsbBurstEveryMs : m_mountsFd >= 0 ? kUsbPollMs : kUsbPollNoWatchMs;
        if (now - m_lastUsb >= usbEvery) { m_lastUsb = now; pollUsb(); }
        if (now - m_lastOta >= 3000) { m_lastOta = now; pollOta(); }
        // the service caches its answer for 10 s: asking more often is pointless
        if (now - m_lastNet >= 15000) { m_lastNet = now; pollNet(); }
        // the BitPerfect light says what the signal path says: asked again
        // soon after what it depends on changes (track, prefs, volume, player),
        // and every few seconds while playing -- its proof is the DAC's
        // hw_params, which follow the stream
        if (m_connected && m_playing && !m_roon && !m_pathInFlight
            && now - m_lastPath >= (signalPathQuery() != m_pathQuery ? 1000 : 5000)) {
            m_lastPath = now;
            pollSignalPath();
        }
        // 🚨 Lyrion o il player non rispondono piu' (o un play ottimista non e'
        // stato confermato): non si suona. Prima `playing` restava vero per
        // sempre a Lyrion fermo — niente salvaschermo, animazioni del Now
        // Playing a 30 Hz senza fine, avanzamento che contava da solo.
        if (m_playing && !m_roon) {
            const bool held = now < m_playHoldUntil;
            const bool unconfirmed = m_playHoldUntil > 0 && !held && m_lastStatusOkSent <= m_playCmdAt;
            const bool stale = !held && now - m_lastStatusOk >= kStatusStaleMs;
            if (unconfirmed || stale) {
                qInfo("player: %s, not playing any more", unconfirmed ? "play not confirmed by Lyrion" : "no status from Lyrion");
                m_playing = false; m_playHoldUntil = 0;
                derive();
                emit controlsChanged();
            }
        }
        if (m_playHoldUntil > 0 && now >= m_playHoldUntil) m_playHoldUntil = 0;
        // l'avanzamento scorre in locale fra un poll e l'altro (app.c)
        if (m_playing && m_duration > 0 && now - m_lastElapsedTick >= 500) {
            m_lastElapsedTick = now;
            m_elapsed += 0.5;
            if (m_elapsed > m_duration) m_elapsed = m_duration;
            emit progressChanged();
        }
        flushVolume();
    });
}

void Player::start() {
    connect(Api::instance(), &Api::lmsBaseChanged, this, &Player::onLmsHostChanged);
    m_lookupSince = m_clock.elapsed();
    fetchLocalName();
    findPlayer();
    pollSettings();
    pollUsb();
    pollOta();
    pollNet();
    m_lastSettings = m_lastUsb = m_lastOta = m_lastNet = m_clock.elapsed();
    watchMounts();
    m_tick.start();
}

// Il kernel segnala ogni cambio della tabella dei mount con POLLPRI su
// /proc/self/mounts (finche' il file non viene riletto). Una chiavetta che
// sources_server adotta viene montata: e' il momento di guardare /api/sources.
void Player::watchMounts() {
#ifdef Q_OS_LINUX
    int fd = ::open("/proc/self/mounts", O_RDONLY | O_CLOEXEC);
    if (fd < 0) { qWarning("player: cannot watch the mount table, USB polled every %llds", (long long)(kUsbPollNoWatchMs / 1000)); return; }
    m_mountsFd = fd;
    auto drain = [fd]() {
        // rileggere tutto il file azzera l'avviso, se no torna subito
        char buf[4096];
        ::lseek(fd, 0, SEEK_SET);
        while (::read(fd, buf, sizeof buf) > 0) {}
    };
    drain();
    auto *sn = new QSocketNotifier(fd, QSocketNotifier::Exception, this);
    connect(sn, &QSocketNotifier::activated, this, [this, drain]() {
        drain();
        const qint64 now = m_clock.elapsed();
        // il primo giro fra un secondo (il tempo di salvare la sorgente), poi
        // ogni 2 s per 10 s
        m_lastUsb = qMin(m_lastUsb, now - kUsbBurstEveryMs + 1000);
        m_usbBurstUntil = now + kUsbBurstMs;
    });
#endif
}

void Player::callJs(QJSValue cb, const QVariantList &args) {
    if (!cb.isCallable()) return;
    QJSEngine *eng = Api::instance()->engine();
    QJSValueList a;
    for (const QVariant &v : args) a << (eng ? eng->toScriptValue(v) : QJSValue(v.toString()));
    QJSValue r = cb.call(a);
    if (r.isError()) qWarning("player: errore nella callback: %s", qPrintable(r.toString()));
}

// ─── player locale ─────────────────────────────────────────────────────────
// How long, after start-up or a change of Lyrion, we wait for our own player
// to register before falling back to someone else's (#99). On its own Lyrion
// the match is immediate; on somebody else's, squeezelite comes up after the
// UI and needs a few seconds to connect.
static const qint64 kOwnPlayerGraceMs = 30000;

void Player::findPlayer() {
    m_lastFind = m_clock.elapsed();
    Api::instance()->lmsRequest("", {"players", "0", "50"}, [this](bool ok, const QVariant &data, int) {
        if (!ok) { if (m_connected) { m_connected = false; emit connectedChanged(); } return; }
        QVariantList loop = data.toMap().value("result").toMap().value("players_loop").toList();
        QString id, name;
        bool matched = false;
        // 🚨 Ci si riconosce dal NOME (quello dato a squeezelite con -n), come fa
        // il kiosk Electron. L'indirizzo di partenza non basta: se l'apparecchio
        // segue il Lyrion di un altro, il nostro squeezelite non arriva piu' da
        // loopback ma dalla rete, e si finiva col pilotare il lettore altrui —
        // now playing, copertine e liste erano di un altro apparecchio.
        if (!m_localName.isEmpty()) {
            for (const QVariant &p : loop) {
                QVariantMap m = p.toMap();
                if (m.value("name").toString() == m_localName && !m.value("playerid").toString().isEmpty()) {
                    id = m.value("playerid").toString(); name = m.value("name").toString(); matched = true; break;
                }
            }
        }
        if (matched && (id != m_ownId || name != m_ownName)) { m_ownId = id; m_ownName = name; emit playerChanged(); }
        // The user is driving another player: keep it as long as it is on the
        // list; once it is gone (phone disconnected) go back to our own.
        if (!m_pinnedId.isEmpty()) {
            for (const QVariant &p : loop) {
                QVariantMap m = p.toMap();
                if (m.value("playerid").toString() == m_pinnedId) {
                    if (!m_connected) switchTo(m_pinnedId, m.value("name").toString());
                    return;
                }
            }
            qInfo("player: \"%s\" left Lyrion, back to our own player", qPrintable(m_pinnedId));
            m_pinnedId.clear();
            emit playerChanged();
            if (!matched) { if (m_connected) { m_connected = false; emit connectedChanged(); } return; }
        }
        if (!matched) {
            // Our own player is not on the list (yet). While we are already on
            // a stand-in, keep it; otherwise, if we know our name, give
            // squeezelite time to register instead of grabbing whatever is
            // first — on a shared Lyrion that was somebody's phone, and the
            // kiosk kept driving it until the next reboot (#99).
            if (m_connected) return;
            if (!m_localName.isEmpty() && m_clock.elapsed() - m_lookupSince < kOwnPlayerGraceMs) return;
            for (const QVariant &p : loop) {                       // ripiego: squeezelite locale, ip su loopback
                QVariantMap m = p.toMap();
                if (m.value("ip").toString().startsWith("127.0.0.1") && !m.value("playerid").toString().isEmpty()) {
                    id = m.value("playerid").toString(); name = m.value("name").toString(); break;
                }
            }
            if (id.isEmpty() && !loop.isEmpty()) {
                QVariantMap m = loop.first().toMap();
                id = m.value("playerid").toString(); name = m.value("name").toString();
            }
            if (id.isEmpty()) return;
            qInfo("player: own player \"%s\" not on Lyrion, using \"%s\" meanwhile", qPrintable(m_localName), qPrintable(name));
        }
        m_playerProvisional = !matched;
        if (m_connected && id == m_playerId) return;
        if (m_connected) qInfo("player: switching to own player \"%s\"", qPrintable(name));
        switchTo(id, name);
    }, 4000);
}

// Perché il nostro player non è sul Lyrion che seguiamo. L'api_server lo
// riconosce per MAC (più affidabile del nome usato qui) e dice se il server
// risponde, se il player è presente e se squeezelite è acceso. Alimenta solo
// il messaggio dell'overlay: la scelta del player resta a findPlayer().
void Player::pollOwnStatus() {
    Api *api = Api::instance();
    api->request("GET", api->apiBase() + "/own_player_status", {}, [this](bool ok, const QVariant &d, int) {
        if (!ok) return;                      // api_server non raggiungibile: si lascia lo stato com'è
        const QVariantMap m = d.toMap();
        const bool reachable = m.value("server_reachable").toBool();
        const bool present = m.value("own_player_present").toBool();
        const bool sqRunning = m.value("squeezelite_running").toBool();
        const bool rawMissing = reachable && !present;
        // Debounce: il player sparisce per qualche secondo a ogni riavvio di
        // squeezelite o rescan di Lyrion. Mostriamo l'overlay solo se manca
        // senza interruzioni da almeno kOwnPlayerGraceMs (la stessa pazienza di
        // findPlayer), così non lampeggia sui transitori; una sola risposta
        // "presente" azzera il conteggio.
        const qint64 now = m_clock.elapsed();
        if (!rawMissing) m_missingSince = 0;
        else if (m_missingSince == 0) m_missingSince = now;
        const bool missing = rawMissing && now - m_missingSince >= kOwnPlayerGraceMs;
        const bool down = missing && !sqRunning;
        if (reachable != m_serverReachable || missing != m_ownPlayerMissing || down != m_playerProcessDown) {
            m_serverReachable = reachable;
            m_ownPlayerMissing = missing;
            m_playerProcessDown = down;
            emit linkDiagChanged();
        }
    }, 5000);
}

// Riporta il player su questo dispositivo: set_lms_role('local') riscrive
// -s 127.0.0.1, riaccende il Lyrion locale e ri-esegue squeezelite, che si
// riconnette qui; findPlayer lo ritrova e l'overlay sparisce.
void Player::bringPlayerHome(const QJSValue &cb) {
    QJSValue f = cb;
    Api *api = Api::instance();
    api->request("POST", api->apiBase() + "/lms_role",
                 QByteArray("{\"mode\":\"local\"}"), [this, f](bool ok, const QVariant &d, int) mutable {
        // si rilegge subito il motivo e si ritenta la connessione
        m_lastOwnStatus = 0;
        findPlayer();
        if (f.isCallable()) callJs(f, {ok, d});
    }, 15000);
}

// The player we drive from now on: everything that was cached for the old
// one (artwork key above all) starts over, the status is fetched right away.
void Player::switchTo(const QString &id, const QString &name) {
    m_playerId = id; m_playerName = name.isEmpty() ? id : name;
    m_connected = true;
    m_artKey.clear();
    emit connectedChanged(); emit playerChanged();
    m_favKey.clear();
    pollPrefs(); m_wantNow = true;
}

void Player::selectPlayer(const QString &id, const QString &name) {
    if (id.isEmpty() || id == m_ownId) {
        if (m_pinnedId.isEmpty()) return;
        m_pinnedId.clear();
        qInfo("player: back to our own player");
        if (!m_ownId.isEmpty()) switchTo(m_ownId, m_ownName);
        else { m_connected = false; emit connectedChanged(); emit playerChanged(); findPlayer(); }
        return;
    }
    if (id == m_pinnedId) return;
    m_pinnedId = id;
    m_playerProvisional = false;      // a deliberate choice is never a stand-in
    qInfo("player: driving \"%s\" (%s)", qPrintable(name), qPrintable(id));
    switchTo(id, name);
}

void Player::players(const QJSValue &cb) {
    QJSValue f = cb;
    Api::instance()->lmsRequest("", {"players", "0", "50"}, [this, f](bool ok, const QVariant &data, int) mutable {
        QVariantList out;
        for (const QVariant &p : data.toMap().value("result").toMap().value("players_loop").toList()) {
            QVariantMap m = p.toMap();
            const QString pid = m.value("playerid").toString();
            if (pid.isEmpty()) continue;
            QVariantMap e;
            e["id"] = pid; e["name"] = m.value("name").toString();
            e["isOwn"] = !m_ownId.isEmpty() ? pid == m_ownId : m.value("name").toString() == m_localName;
            e["connected"] = m.value("connected").toInt() != 0;
            // power state of each player: the on-screen "move the music here"
            // needs it — a destination that is off (power 0) must be powered on
            // before sync/unsync, or the whole group stops.
            e["power"] = m.value("power").toInt() != 0;
            out << e;
        }
        callJs(f, {ok, QVariant(out)});
    }, 8000);
}

// Il nome che questo apparecchio ha su Lyrion: lo tiene l'api_server (e' il -n
// passato a squeezelite). Serve a riconoscere il PROPRIO lettore in un elenco
// che, su un server condiviso, contiene anche quelli degli altri.
void Player::fetchLocalName() {
    m_lastNameFetch = m_clock.elapsed();
    Api *api = Api::instance();
    api->request("GET", api->apiBase() + "/player_name", {}, [this](bool ok, const QVariant &d, int) {
        if (!ok) return;
        const QString n = d.toMap().value("name").toString();
        if (n.isEmpty() || n == m_localName) return;
        m_localName = n;
        // a new name (first read, or renamed from the settings): whatever we
        // are on now is only a stand-in until the player with THIS name is found
        m_playerProvisional = true;
        findPlayer();
    }, 5000);
}

// L'apparecchio ha cambiato Lyrion (proprio ↔ quello di un altro): il lettore
// va ritrovato la' dentro, e l'indirizzo della copertina rifatto da capo —
// updateArtwork() salta il lavoro se la "chiave" non cambia, e la chiave non
// contiene l'host.
void Player::onLmsHostChanged() {
    m_playerId.clear();
    m_artKey.clear();
    m_playerProvisional = false;
    m_pinnedId.clear(); m_ownId.clear(); m_ownName.clear();
    emit playerChanged();
    m_lookupSince = m_clock.elapsed();
    if (m_connected) { m_connected = false; emit connectedChanged(); }
    m_wantNow = true;
    fetchLocalName();
    findPlayer();
}

static QString S(const QVariantMap &m, const char *k) { return m.value(k).toString(); }

void Player::pollStatus() {
    m_statusInFlight = true;
    const qint64 sentAt = m_clock.elapsed();
    Api::instance()->lmsRequest(m_playerId, {"status", "-", "1", "tags:aldoTINxcKues"}, [this, sentAt](bool ok, const QVariant &data, int) {
        m_statusInFlight = false;
        QVariantMap r = data.toMap().value("result").toMap();
        if (!ok || r.isEmpty()) {
            // `playing` lo spegne il giro del tick dopo kStatusStaleMs: un solo
            // errore di passaggio non fa sfarfallare animazioni e salvaschermo
            if (m_connected) { m_connected = false; emit connectedChanged(); }
            return;
        }
        m_lastStatusOk = m_clock.elapsed();
        m_lastStatusOkSent = sentAt;
        if (!m_connected) { m_connected = true; emit connectedChanged(); }
        // #99: Lyrion names, in every status, the player it belongs to. If that
        // is not us (stale pick from before our squeezelite registered, or a
        // rename), treat the current player as a stand-in: the tick goes back
        // to looking for our own one.
        const QString owner = S(r, "player_name");
        if (m_pinnedId.isEmpty() && !m_playerProvisional && !m_localName.isEmpty() && !owner.isEmpty() && owner != m_localName) {
            qInfo("player: status belongs to \"%s\", we are \"%s\": looking for our own player again", qPrintable(owner), qPrintable(m_localName));
            m_playerProvisional = true;
        }
        // Roon's zone is on screen: Lyrion's idle status must not paint over it
        if (m_roon) return;
        bool playing = S(r, "mode") == "play";
        // a player that does not report it counts as on
        bool power = !r.contains("power") || r.value("power").toInt() != 0;
        // sync: a player synced as a SLAVE always reports its own mode as stop
        // and power 0 — the real transport state (playing, powered) lives only on
        // the group master. Without this the kiosk driving a slave never saw
        // "playing": the play button flipped back each poll and the VU meters
        // stayed dim, even though the local squeezelite was actually playing.
        // Take play/power from the master (cached, refreshed below); volume,
        // queue, time and metadata stay the slave's own.
        const QString syncMaster = S(r, "sync_master");
        const bool syncedSlave = !syncMaster.isEmpty() && syncMaster != m_playerId;
        if (syncedSlave) { playing = m_groupPlaying; power = m_groupPower; }
        // a play/pause sent AFTER this question: the answer is older than the
        // command and must not undo it (the next poll tells the truth)
        if (m_playCmdAt >= sentAt) playing = m_playing;
        if (syncedSlave) refreshGroupPlayState(syncMaster);
        double elapsed = r.value("time").toDouble(), duration = r.value("duration").toDouble();
        int volume = r.value("mixer volume").toInt(), index = r.value("playlist_cur_index").toInt();
        int total = r.value("playlist_tracks").toInt(), repeat = r.value("playlist repeat").toInt();
        int shuffle = r.value("playlist shuffle").toInt(), sleep = r.value("will_sleep_in").toInt();
        QString currentTitle = S(r, "current_title");
        QVariantList pl = r.value("playlist_loop").toList();
        QVariantMap tr = pl.isEmpty() ? QVariantMap() : pl.first().toMap();
        QString title = S(tr, "title"), artist = S(tr, "artist"), album = S(tr, "album");
        QString coverid = S(tr, "coverid"), aurl = S(tr, "artwork_url"), bitrate = S(tr, "bitrate");
        QString type = S(tr, "type"), id = S(tr, "id"), url = S(tr, "url"), rawTitle = title;
        QString albumId = S(tr, "album_id"), artistId = S(tr, "artist_id");
        int ssize = tr.value("samplesize").toInt();
        double srate = tr.value("samplerate").toDouble();
        bool remote = tr.value("remote").toInt() != 0;
        // an internet radio names its station here (tag N); the title and
        // artist are the song playing on it
        QString station = remote ? S(tr, "remote_title") : QString();
        if (duration == 0) duration = tr.value("duration").toDouble();
        if (remote && artist.isEmpty() && title != station) {  // "Artista - Titolo" nel solo title
            int sep = title.indexOf(" - ");               // (not the station's own name, before a song is known)
            if (sep > 0) { artist = title.left(sep); title = title.mid(sep + 3); }
        }

        bool meta = title != m_title || artist != m_artist || album != m_album || type != m_type ||
                    ssize != m_sampleSize || srate != m_sampleRate || id != m_id || coverid != m_coverId ||
                    remote != m_remote || bitrate != m_bitrate || url != m_url || albumId != m_albumId || artistId != m_artistId ||
                    station != m_stationName;
        bool track = title != m_title || artist != m_artist || album != m_album;
        bool prog = std::fabs(elapsed - m_elapsed) > 0.4 || std::fabs(duration - m_duration) > 0.4;
        bool ctl = playing != m_playing || power != m_power || volume != m_volume || shuffle != m_shuffle || repeat != m_repeat ||
                   sleep != m_sleepSecs || index != m_index || total != m_total;
        m_title = title; m_artist = artist; m_album = album; m_type = type; m_sampleSize = ssize; m_sampleRate = srate;
        m_id = id; m_coverId = coverid; m_artworkUrlLms = aurl; m_remote = remote; m_bitrate = bitrate; m_currentTitle = currentTitle;
        m_url = url; m_rawTitle = rawTitle; m_albumId = albumId; m_artistId = artistId; m_stationName = station;
        m_elapsed = elapsed; m_duration = duration;
        m_playing = playing; m_power = power; m_volume = volume; m_shuffle = shuffle; m_repeat = repeat; m_sleepSecs = sleep; m_index = index; m_total = total;
        m_lastElapsedTick = m_clock.elapsed();
        if (meta) { derive(); emit metaChanged(); }
        if (prog) emit progressChanged();
        if (ctl) { derive(); emit controlsChanged(); }
        if (track) emit trackChanged();
        updateArtwork();
        checkFavorite();
    }, 8000);
}

// Roon as the source of Now Playing. api_server's arbiter decides who has the
// DAC (`active`); here its answer only replaces what pollStatus would have set.
void Player::pollRoon() {
    m_roonInFlight = true;
    const qint64 sentAt = m_clock.elapsed();
    Api *api = Api::instance();
    api->request("GET", api->apiBase() + "/roon/now", QByteArray(), [this, sentAt](bool ok, const QVariant &data, int) {
        m_roonInFlight = false;
        const QVariantMap r = ok ? data.toMap() : QVariantMap();
        const bool linked = r.value("linked").toBool();
        const QString zone = S(r, "zone");
        if (linked != m_roonLinked || zone != m_roonZone) { m_roonLinked = linked; m_roonZone = zone; emit roonLinkedChanged(); }
        if (!r.value("active").toBool()) m_roonHidden = false;     // Roon stopped: its next start is shown again
        const bool active = r.value("active").toBool() && !m_roonHidden;
        if (!active) {
            if (!m_roon) return;
            // back to Lyrion: its next status differs from what is shown and repaints everything
            m_roon = false;
            m_playing = false; m_artKey.clear(); m_roonVolFixed = false;
            m_roonOutKind.clear(); m_roonOutDsd.clear(); m_roonOutBits = m_roonOutRate = 0;
            m_wantNow = true;
            derive();
            emit sourceChanged();
            emit controlsChanged();
            return;
        }
        const bool entering = !m_roon;
        m_roon = true;
        bool playing = S(r, "state") == "play";
        if (m_playCmdAt >= sentAt) playing = m_playing;          // older than a play/pause just sent
        const QString title = S(r, "title"), artist = S(r, "artist"), album = S(r, "album");
        const double elapsed = r.value("elapsed").toDouble(), duration = r.value("duration").toDouble();
        const bool volFixed = !r.value("volume").isValid() || r.value("volume").isNull();
        const int volume = volFixed ? 100 : r.value("volume").toInt();
        const bool muted = r.value("muted").toBool();
        const int shuffle = r.value("shuffle").toBool() ? 1 : 0;
        const QString rep = S(r, "repeat");
        const int repeat = rep == "one" ? 1 : rep == "all" ? 2 : 0;
        const QString art = S(r, "image");
        const QVariantMap o = r.value("output").toMap();           // empty while the DAC is closed
        const QString oKind = S(o, "kind"), oDsd = S(o, "dsd");
        const int oBits = o.value("bits").toInt(), oRate = o.value("rate").toInt();
        const bool fmt = oKind != m_roonOutKind || oDsd != m_roonOutDsd || oBits != m_roonOutBits || oRate != m_roonOutRate;
        m_roonOutKind = oKind; m_roonOutDsd = oDsd; m_roonOutBits = oBits; m_roonOutRate = oRate;

        const bool track = title != m_title || artist != m_artist || album != m_album;
        const bool meta = entering || track || fmt || !m_id.isEmpty() || !m_type.isEmpty();
        const bool prog = entering || std::fabs(elapsed - m_elapsed) > 1.5 || std::fabs(duration - m_duration) > 0.4;
        const bool ctl = entering || playing != m_playing || volume != m_volume || muted != m_muted || shuffle != m_shuffle ||
                         repeat != m_repeat || volFixed != m_roonVolFixed;
        m_title = title; m_artist = artist; m_album = album; m_rawTitle = title;
        m_type.clear(); m_sampleSize = 0; m_sampleRate = 0; m_bitrate.clear();
        m_id.clear(); m_coverId.clear(); m_artworkUrlLms.clear(); m_currentTitle.clear(); m_url.clear();
        m_albumId.clear(); m_artistId.clear(); m_stationName.clear(); m_remote = false;
        if (prog) { m_elapsed = elapsed; m_duration = duration; m_lastElapsedTick = m_clock.elapsed(); }
        m_playing = playing; m_power = true; m_volume = volume; m_muted = muted; m_shuffle = shuffle; m_repeat = repeat;
        m_sleepSecs = 0; m_index = 0; m_total = 0; m_roonVolFixed = volFixed;
        if (entering) emit sourceChanged();
        if (meta || ctl) derive();
        if (meta) emit metaChanged();
        if (prog) emit progressChanged();
        if (ctl) emit controlsChanged();
        if (track || entering) emit trackChanged();
        if (art != m_artworkUrl) { m_artworkUrl = art; emit artworkChanged(); }
        if (m_favorite || m_favAvail) { m_favorite = false; m_favAvail = false; m_favKey.clear(); emit favoriteChanged(); }
    }, 4000);
}

void Player::showRoon(bool on) {
    m_roonHidden = !on;
    if (on && !m_roon) roonControl("play");     // the arbiter pauses Lyrion and frees the DAC
    m_lastRoon = 0;                             // ask /roon/now again at once
}

void Player::roonControl(const QString &action, const QVariant &value) {
    QVariantMap body{{"action", action}};
    if (value.isValid()) body["value"] = value;
    Api *api = Api::instance();
    api->request("POST", api->apiBase() + "/roon/control", QJsonDocument::fromVariant(body).toJson(QJsonDocument::Compact),
                 [this](bool, const QVariant &, int) { m_wantNow = true; }, 12000);
}

// sync slave: fetch the group master's real transport (play/pause, power) and
// cache it in m_groupPlaying/m_groupPower for pollStatus to apply. Also push the
// change straight away so the play button and VU react without a poll of lag.
void Player::refreshGroupPlayState(const QString &master) {
    const qint64 now = m_clock.elapsed();
    if (now - m_lastGroupPoll < 400) return;   // one poll already drives this; don't pile up
    m_lastGroupPoll = now;
    const qint64 sentAt = now;
    Api::instance()->lmsRequest(master, {"status", "-", "0"}, [this, sentAt](bool ok, const QVariant &data, int) {
        if (!ok) return;
        QVariantMap r = data.toMap().value("result").toMap();
        if (r.isEmpty()) return;
        bool playing = S(r, "mode") == "play";
        bool power = !r.contains("power") || r.value("power").toInt() != 0;
        // a play/pause we sent more recently wins (optimistic guard, as in pollStatus)
        if (m_playCmdAt >= sentAt) playing = m_playing;
        m_groupPlaying = playing; m_groupPower = power;
        bool ctl = playing != m_playing || power != m_power;
        m_playing = playing; m_power = power;
        if (ctl) { derive(); emit controlsChanged(); }
    }, 8000);
}

void Player::pollPrefs() {
    static const char *names[4] = {"replayGainMode", "transitionType", "transitionDuration", "digitalVolumeControl"};
    for (int i = 0; i < 4; i++) {
        QString name = names[i];
        Api::instance()->lmsRequest(m_playerId, {"playerpref", name, "?"}, [this, i](bool ok, const QVariant &data, int) {
            if (!ok) return;
            QVariant v = data.toMap().value("result").toMap().value("_p2");
            if (!v.isValid()) return;
            QString s = v.toString();
            QString *dst = i == 0 ? &m_prefRg : i == 1 ? &m_prefTrType : i == 2 ? &m_prefTrDur : &m_prefDigVol;
            if (*dst == s) return;
            *dst = s;
            derive();
            emit modeChanged();
        }, 4000);
    }
    // Lyrion's mute is a flag of its own: the volume in `status` stays what it
    // was, so the speaker icon needs this to know
    Api::instance()->lmsRequest(m_playerId, {"mixer", "muting", "?"}, [this](bool ok, const QVariant &data, int) {
        if (!ok) return;
        QVariant v = data.toMap().value("result").toMap().value("_muting");
        if (!v.isValid()) return;
        bool m = v.toInt() != 0;
        if (m != m_muted) { m_muted = m; emit controlsChanged(); }
    }, 4000);
}

void Player::refreshPrefs() { if (m_connected) pollPrefs(); }

// ─── preferiti ─────────────────────────────────────────────────────────────
// Once per track: a local track is looked up by id, a stream by URL. The
// answer also says where the favourite sits (`index`), which is what
// `favorites delete` wants.
void Player::checkFavorite() {
    QString key = (!m_id.isEmpty() && !m_remote) ? m_id : m_url;
    if (key.isEmpty()) {
        m_favKey.clear();
        if (m_favorite) { m_favorite = false; m_favIndex.clear(); emit favoriteChanged(); }
        return;
    }
    if (key == m_favKey) return;
    m_favKey = key;
    favoriteExists(key, QJSValue());
}

void Player::favoriteExists(const QString &what, const QJSValue &cb) {
    if (what.isEmpty() || m_playerId.isEmpty()) { callJs(cb, {false, QString()}); return; }
    QJSValue f = cb;
    const QString key = what;
    Api::instance()->lmsRequest(m_playerId, {"favorites", "exists", what}, [this, f, key](bool ok, const QVariant &data, int) mutable {
        QVariantMap r = data.toMap().value("result").toMap();
        bool avail = ok && r.contains("exists");
        bool ex = avail && r.value("exists").toInt() != 0;
        QString idx = ex ? r.value("index").toString() : QString();
        if (key == m_favKey && (avail != m_favAvail || ex != m_favorite || idx != m_favIndex)) {
            m_favAvail = avail; m_favorite = ex; m_favIndex = idx;
            emit favoriteChanged();
        }
        callJs(f, {ex, idx});
    }, 6000);
}

void Player::favoriteAdd(const QString &url, const QString &title, const QString &type, const QString &icon, const QJSValue &cb) {
    if (url.isEmpty() || m_playerId.isEmpty()) { callJs(cb, {false}); return; }
    QVariantList params = {"favorites", "add", "url:" + url, "title:" + (title.isEmpty() ? url : title),
                           "type:" + (type == "playlist" ? QString("playlist") : QString("audio"))};
    if (!icon.isEmpty()) params << "icon:" + icon;
    QJSValue f = cb;
    Api::instance()->lmsRequest(m_playerId, params, [this, f, url](bool ok, const QVariant &data, int) mutable {
        bool done = ok && data.toMap().value("result").toMap().value("count").toInt() > 0;
        if (url == m_url || url == m_favKey) { m_favKey.clear(); checkFavorite(); }
        callJs(f, {done});
    }, 8000);
}

void Player::favoriteDelete(const QString &index, const QJSValue &cb) {
    if (index.isEmpty() || m_playerId.isEmpty()) { callJs(cb, {false}); return; }
    QJSValue f = cb;
    Api::instance()->lmsRequest(m_playerId, {"favorites", "delete", "item_id:" + index}, [this, f](bool ok, const QVariant &, int) mutable {
        m_favKey.clear(); checkFavorite();
        callJs(f, {ok});
    }, 8000);
}

void Player::toggleFavorite() {
    if (!m_favAvail || m_playerId.isEmpty()) return;
    if (m_favorite) {
        if (m_favIndex.isEmpty()) return;
        m_favorite = false; emit favoriteChanged();          // optimistic, the re-check follows
        favoriteDelete(m_favIndex, QJSValue());
    } else {
        if (m_url.isEmpty()) return;
        m_favorite = true; emit favoriteChanged();
        favoriteAdd(m_url, m_rawTitle.isEmpty() ? m_title : m_rawTitle, "audio", QString(), QJSValue());
    }
}

// The Now Playing animations the kiosk knows how to draw (assets/anim/<id>).
// A built-in scene or one installed from the animation store: any id of the
// store's shape (api_server _ANIM_ID_RE); the API only ever reports one it has.
static bool isNpAnimation(const QString &v) {
    static const QRegularExpression id(QStringLiteral("^[a-z0-9][a-z0-9_-]{0,40}$"));
    return id.match(v).hasMatch();
}

void Player::pollSettings() {
    Api *a = Api::instance();
    a->request("GET", a->apiBase() + "/nowplaying_autoexpand", {}, [this](bool ok, const QVariant &d, int) {
        if (!ok || d.typeId() != QMetaType::QVariantMap) return;
        int v = d.toMap().value("seconds").toInt();
        if (v != m_autoexpand) { m_autoexpand = v; emit settingsChanged(); }
    }, 3000);
    a->request("GET", a->apiBase() + "/vu_meter", {}, [this](bool ok, const QVariant &d, int) {
        if (!ok || d.typeId() != QMetaType::QVariantMap) return;
        bool v = d.toMap().value("enabled", true).toBool();
        if (v != m_vuEnabled) { m_vuEnabled = v; emit settingsChanged(); }
    }, 3000);
    a->request("GET", a->apiBase() + "/vu_style", {}, [this](bool ok, const QVariant &d, int) {
        if (!ok || d.typeId() != QMetaType::QVariantMap) return;
        const QString v = d.toMap().value("style").toString();
        if (!v.isEmpty() && v != m_vuStyle) { m_vuStyle = v; emit settingsChanged(); }
    }, 3000);
    a->request("GET", a->apiBase() + "/nowplaying_animation", {}, [this](bool ok, const QVariant &d, int) {
        if (!ok || d.typeId() != QMetaType::QVariantMap) return;
        const QString v = d.toMap().value("animation").toString();
        if (!isNpAnimation(v) || v == m_npAnimation) return;
        m_npAnimation = v;
        emit settingsChanged();
    }, 3000);
    a->request("GET", a->apiBase() + "/spectrum_style", {}, [this](bool ok, const QVariant &d, int) {
        if (!ok || d.typeId() != QMetaType::QVariantMap) return;
        const QString v = d.toMap().value("style").toString();
        if (!v.isEmpty() && v != m_spectrumStyle) { m_spectrumStyle = v; emit settingsChanged(); }
    }, 3000);
}
void Player::refreshSettings() { pollSettings(); }

void Player::setVuEnabled(bool on) {
    if (m_vuEnabled == on) return;
    m_vuEnabled = on;
    emit settingsChanged();
}

// Optimistic: the Now Playing screen switches skin right away, the next poll
// confirms what the api_server actually stored.
void Player::setVuStyle(const QString &style) {
    if (style.isEmpty() || m_vuStyle == style) return;
    m_vuStyle = style;
    emit settingsChanged();
}

// Same optimistic pattern as the VU skin; unknown ids are ignored.
void Player::setNpAnimation(const QString &kind) {
    if (!isNpAnimation(kind) || m_npAnimation == kind) return;
    m_npAnimation = kind;
    emit settingsChanged();
}

// Same optimistic pattern: the spectrum scene changes look right away, the
// next poll confirms what the api_server actually stored.
void Player::setSpectrumStyle(const QString &style) {
    if (style.isEmpty() || m_spectrumStyle == style) return;
    m_spectrumStyle = style;
    emit settingsChanged();
}

// Chiavette USB comparse dopo il primo giro (App.jsx / poller.c)
void Player::pollUsb() {
    Api *a = Api::instance();
    a->request("GET", a->srcBase() + "/api/sources", {}, [this](bool ok, const QVariant &d, int) {
        if (!ok || d.typeId() != QMetaType::QVariantMap) return;
        QStringList ids;
        QString fresh;
        for (const QVariant &v : d.toMap().value("sources").toList()) {
            QVariantMap s = v.toMap();
            if (s.value("type").toString() != "usb") continue;
            QString id = s.value("id").toString();
            if (id.isEmpty()) continue;
            ids << id;
            if (m_usbBaseline && fresh.isEmpty() && !m_usbSeen.contains(id)) {
                fresh = s.value("name").toString();
                if (fresh.isEmpty()) fresh = s.value("label").toString();
                if (fresh.isEmpty()) fresh = "USB";
            }
        }
        m_usbBaseline = true;
        m_usbSeen = ids;
        if (!fresh.isEmpty()) emit usbMounted(fresh);
    }, 4000);
}

// 🚨 With no answer the last state is kept (the service restarts during an
// update, for one), so a status that stopped coming left the full-screen
// overlay up for good, with no way out by touch. Past this, the overlay
// offers "Close"; a fresh answer takes the offer back.
static const qint64 kOtaStaleMs = 2 * 60 * 1000;

void Player::pollOta() {
    const bool busy = !m_otaState.isEmpty() && m_otaState != "idle";
    const bool stale = busy && m_clock.elapsed() - m_otaFreshAt >= kOtaStaleMs;
    if (stale != m_otaStale) { m_otaStale = stale; emit otaChanged(); }
    Api *a = Api::instance();
    a->request("GET", a->apiBase() + "/update/status", {}, [this](bool ok, const QVariant &d, int) {
        if (!ok || d.typeId() != QMetaType::QVariantMap) return;
        m_otaFreshAt = m_clock.elapsed();
        const bool wasStale = m_otaStale;
        m_otaStale = false;
        QVariantMap m = d.toMap();
        QString st = m.value("state", "idle").toString(), msg = m.value("message").toString(), kind = m.value("kind").toString();
        int pct = m.value("percent").toInt();
        if (!wasStale && st == m_otaState && msg == m_otaMsg && kind == m_otaKind && pct == m_otaPct) return;
        m_otaState = st; m_otaMsg = msg; m_otaKind = kind; m_otaPct = pct;
        emit otaChanged();
    }, 4000);
}

void Player::pollNet() {
    Api *a = Api::instance();
    a->request("GET", a->apiBase() + "/connectivity", {}, [this](bool ok, const QVariant &d, int) {
        // the service not answering says nothing about the network: keep
        // what we last knew (it restarts during an update, for one)
        if (!ok || d.typeId() != QMetaType::QVariantMap) return;
        QVariantMap m = d.toMap();
        QString st = m.value("state", "offline").toString();
        if (st != "internet" && st != "lan") st = "offline";
        QString ty = m.value("type").toString();
        if (ty != "wired" && ty != "wireless") ty = m_netType;      // offline: keep the last shape
        QString ssid = m.value("ssid").toString(), ip = m.value("ip").toString();
        if (st == m_netState && ty == m_netType && ssid == m_netSsid && ip == m_netIp) return;
        m_netState = st; m_netType = ty; m_netSsid = ssid; m_netIp = ip;
        emit netChanged();
    }, 8000);
}

// What SignalPath.qml asks /signal_path about the track playing now.
QString Player::signalPathQuery() const {
    auto enc = [](const QString &v) { return QString::fromLatin1(QUrl::toPercentEncoding(v)); };
    const bool rg = !m_prefRg.isEmpty() && m_prefRg != "0";
    const bool xfade = !m_prefTrType.isEmpty() && m_prefTrType != "0" && m_prefTrDur.toDouble() > 0;
    return QString("player=%1&type=%2").arg(enc(m_playerId), enc(m_type))
        + QString("&rate=%1&bits=%2&remote=%3").arg(qRound(m_sampleRate)).arg(m_sampleSize).arg(m_remote ? 1 : 0)
        + QString("&rg=%1&xfade=%2&digvol=%3&volume=%4").arg(rg ? 1 : 0).arg(xfade ? 1 : 0)
              .arg(m_prefDigVol == "1" ? 1 : 0).arg(m_volume);
}

void Player::pollSignalPath() {
    const QString q = signalPathQuery();
    m_pathInFlight = true;
    Api *a = Api::instance();
    a->request("GET", a->apiBase() + "/signal_path?" + q, {}, [this, q](bool ok, const QVariant &d, int) {
        m_pathInFlight = false;
        if (!ok || d.typeId() != QMetaType::QVariantMap) return;     // the API restarting: keep what we knew
        const QString v = d.toMap().value("verdict").toString();
        m_pathQuery = q;
        // the DAC closed for a moment (a track starting, a seek): no news
        if (v == "idle" && !m_pathVerdict.isEmpty()) return;
        if (v == m_pathVerdict) return;
        m_pathVerdict = v;
        derive();
    }, 4000);
}

// ─── stato derivato (useLyrionPlayer.js / app.c derive()) ──────────────────
void Player::derive() {
    if (m_roon) {
        // Roon's stream: the track's own format and what Roon did to it stay in
        // Roon. The lights and the chip say what the DAC is fed (the kernel's
        // hw_params, via /roon/now); BitPerfect is never claimed.
        // The bit depth there is the container the Bridge opened, not the
        // music's: a card with no packed 24-bit format gets S32_LE for a
        // 16-bit track. So it is neither shown nor counted as Hi-Res — only
        // the sample rate (above 48 kHz) or DSD is.
        const bool dsd = m_roonOutKind == "dsd", pcm = m_roonOutKind == "pcm";
        m_qPcm = pcm; m_qDsd = dsd;
        m_qHires = dsd || (pcm && m_roonOutRate > 48000);
        if (dsd) m_chip = m_roonOutDsd.isEmpty() ? QStringLiteral("DSD") : m_roonOutDsd;
        else if (pcm) {
            m_chip = QStringLiteral("PCM");
            if (m_roonOutRate) m_chip += QString(" · %1kHz").arg((int)(m_roonOutRate / 1000.0 + 0.5));
        } else m_chip.clear();
        if (m_ledMode != 0 || m_volumeFixed != m_roonVolFixed) { m_ledMode = 0; m_volumeFixed = m_roonVolFixed; emit modeChanged(); }
        return;
    }
    QString t = m_type.toLower();
    bool isDsd = t == "dsf" || t == "dff" || t == "dsd";  // match DSD_TYPES in hifi_signal_path.py
    bool hiresPcm = !isDsd && (m_sampleRate > 44100 || m_sampleSize > 16);
    if (!m_type.isEmpty()) { m_qPcm = !isDsd; m_qHires = isDsd || hiresPcm; m_qDsd = isDsd; }
    else m_qPcm = m_qHires = m_qDsd = false;

    bool rg = m_prefRg != "0";
    bool dva = m_prefDigVol == "1";
    bool fixed = m_prefDigVol == "0";
    bool trn = m_prefTrType != "0" && m_prefTrDur.toDouble() > 0;
    // BitPerfect follows the signal path's verdict (hifi_signal_path.py): only a
    // positive "bitperfect" verdict lights it -- the DAC's own hw_params confirm
    // nothing touched the samples (volume at 100 % or fixed, no DSP, no resample,
    // no DSD/PCM conversion). Another device's player ("unknown") runs on hardware
    // we cannot see, so we never claim bit-perfect for it: the light stays off.
    // Until the first answer (empty/idle), guess from the prefs alone.
    bool bit = m_pathVerdict.isEmpty() || m_pathVerdict == "idle"
        ? !rg && !trn && !(dva && m_volume < 100)
        : m_pathVerdict == "bitperfect";
    bit = m_playing && bit;
    int mode = !m_playing ? 0 : rg ? 2 : (bit ? 1 : 0);
    if (mode != m_ledMode || fixed != m_volumeFixed) { m_ledMode = mode; m_volumeFixed = fixed; emit modeChanged(); }

    if (!m_type.isEmpty()) {
        QString c = m_type.toUpper();
        if (m_sampleSize) c += QString(" · %1bit").arg(m_sampleSize);
        if (m_sampleRate > 0) c += QString(" · %1kHz").arg((int)(m_sampleRate / 1000.0 + 0.5));
        m_chip = c;
    } else m_chip.clear();
}

void Player::setCoverPx(int px) {
    px = qBound(300, px, 2000);
    if (px == m_coverPx) return;
    m_coverPx = px;
    emit coverPxChanged();
    // la chiave contiene solo il brano: la misura e' cambiata sotto, quindi va
    // buttata a mano o l'immagine resterebbe quella piccola fino al brano dopo
    m_artKey.clear();
    updateArtwork();
}

void Player::updateArtwork() {
    // On a radio the picture follows the song on air, and a station often
    // sends it a little after the title: ask again every 10 s for the first
    // 30 s of a song, then leave it alone until the next one.
    // 🚨 It used to be every 10 s for the whole session (elapsed/10 in the
    // key): ~1,000 cover requests an hour to Lyrion, each fetched and resized
    // again, and a freeze of the whole box after hours of radio (2026-09-24).
    // #112: current_title alone does not tell the song. The plugins that give
    // their own metadata (Radio Paradise, ...) leave it on the station's name,
    // with the same track id throughout: the song is its title, artist and
    // album too, and artwork_url (tag K) tells a picture that comes later.
    const qint64 now = m_clock.elapsed();
    const QString song = m_remote ? QStringList{m_currentTitle, m_rawTitle, m_artist, m_album}.join(QChar(0x1f)) : QString();
    if (m_remote && song != m_artSong) {
        m_artSong = song; m_artSongSince = now;
        m_artSeenUrl = m_artworkUrlLms; m_artSeenAt = now;
    } else if (m_remote && m_artworkUrlLms != m_artSeenUrl && now - m_artSeenAt >= 30000) {
        // at most one every 30 s, should a station change its address at every poll
        // (the three rounds below already cover a picture late on its song)
        m_artSeenUrl = m_artworkUrlLms; m_artSeenAt = now;
    }
    qint64 songAge = now - m_artSongSince;
    int round = m_remote ? (int)qMin<qint64>(songAge / 10000, 3) : 0;
    // joined, not arg(): a title may hold a "%1" of its own
    const QString key = QStringList{m_id.left(30), m_coverId, QString::number(m_remote), song,
                                    m_remote ? m_artSeenUrl : QString(), QString::number(round)}.join('|');
    if (key == m_artKey) return;
    m_artKey = key;
    QString url;
    if (m_remote) {
        url = Api::instance()->lmsBase() + "/music/current/cover.jpg?player=" +
              QString::fromLatin1(QUrl::toPercentEncoding(m_playerId)) +
              "&size=" + QString::number(m_coverPx) + "&k=" +
              QString::number(qHash(key));
    } else if (!m_id.isEmpty()) {
        // 🚨 come il kiosk Electron: `/music/<id del brano>/cover?size=N`, con
        // coverid solo come marcatore per la cache. La forma
        // `cover_<W>x<H>_o.jpg` lasciava nere le copertine che Lyrion non sa
        // ridimensionare in quel modo.
        url = Api::instance()->lmsBase() + "/music/" + m_id + "/cover?size=" + QString::number(m_coverPx);
        if (!m_coverId.isEmpty()) url += "&coverid=" + QString::fromLatin1(QUrl::toPercentEncoding(m_coverId));
    }
    if (url != m_artworkUrl) { m_artworkUrl = url; emit artworkChanged(); }
}

// ─── comandi ───────────────────────────────────────────────────────────────
// The same command, queuing instead of playing: Lyrion's "load / play this"
// commands start the music at once, their "add" counterparts do not. Empty
// when `params` does not start other music.
static QVariantList queuedForm(const QVariantList &params) {
    QStringList p;
    for (const QVariant &v : params) p << v.toString();
    QVariantList q = params;
    if (p.size() >= 2 && p[0] == "playlistcontrol" && p.contains("cmd:load")) { q[p.indexOf("cmd:load")] = "cmd:add"; return q; }
    if (p.size() >= 3 && p[0] == "playlist" && p[1] == "play") { q[1] = "add"; return q; }
    if (p.size() >= 3 && p[0] == "playlist" && p[1] == "loadtracks") { q[1] = "addtracks"; return q; }
    // an app's item: <app> playlist play item_id:...
    if (p.size() >= 4 && p[0] != "playlist" && p[1] == "playlist" && p[2] == "play") { q[2] = "add"; return q; }
    return {};
}

void Player::cmd(const QVariantList &params) {
    if (m_playerId.isEmpty()) return;
    // The CD changer on screen: the music starts once its disc is in the
    // drive, so other music is put in the queue without playing -- the queue
    // emptied first, as the "load" or "play" would have done -- and the
    // changer is told (startHeld) to load the disc and then play. Lyrion never
    // starts it early, so nothing has to be paused afterwards.
    if (m_holdStarts) {
        const QVariantList queued = queuedForm(params);
        if (!queued.isEmpty()) {
            Api *a = Api::instance();
            const QString id = m_playerId;
            a->lmsRequest(id, QVariantList{"playlist", "clear"}, [this, a, id, queued](bool, const QVariant &, int) {
                a->lmsRequest(id, queued, [this](bool, const QVariant &, int) { m_wantNow = true; emit startHeld(); }, 8000);
            }, 8000);
            return;
        }
    }
    // (gli array QML si convertono da soli in QVariantList: qui basta l'id)
    Api::instance()->lmsRequest(m_playerId, params, [this](bool, const QVariant &, int) { m_wantNow = true; }, 8000);
}
void Player::refresh() { m_wantNow = true; }
void Player::stopPlayback() { if (m_roon) roonControl("stop"); else cmd({"stop"}); }

void Player::play(bool on) {
    if (m_roon) {
        m_playCmdAt = m_clock.elapsed();
        roonControl(on ? "play" : "pause");
        if (m_playing != on) { m_playing = on; emit controlsChanged(); }
        return;
    }
    if (m_playerId.isEmpty()) return;             // nessun player: niente da far finta di suonare
    // Ottimista, ma con la rete di sicurezza: un comando che non arriva a
    // Lyrion rimette subito "fermo", e un play che nessuno `status` successivo
    // conferma entro kPlayConfirmMs si spegne dal tick.
    const qint64 now = m_clock.elapsed();
    const int seq = ++m_playSeq;
    m_playCmdAt = now;
    m_playHoldUntil = on ? now + kPlayConfirmMs : 0;
    Api::instance()->lmsRequest(m_playerId, on ? QVariantList{"play"} : QVariantList{"pause", "1"},
                                [this, on, seq](bool ok, const QVariant &, int) {
        m_wantNow = true;
        if (ok || seq != m_playSeq) return;
        m_playHoldUntil = 0;
        // play fallito: non suona. Pausa fallita: lo dira' il prossimo status
        // (o, a Lyrion muto, resta fermo, che e' lo stato sicuro)
        if (on && m_playing) { m_playing = false; derive(); emit controlsChanged(); }
    }, 8000);
    if (m_playing != on) { m_playing = on; derive(); emit controlsChanged(); }
}
void Player::togglePlay() { play(!m_playing); }
void Player::next() { if (m_roon) roonControl("next"); else cmd({"playlist", "index", "+1"}); }
void Player::prev() { if (m_roon) roonControl("previous"); else cmd({"playlist", "index", "-1"}); }
void Player::seek(double s) {
    if (s < 0) s = 0;
    if (m_roon) roonControl("seek", s);
    else cmd({"time", QString::number(s, 'f', 1)});
    m_lastElapsedTick = m_clock.elapsed();
    m_elapsed = s;
    emit progressChanged();
}
void Player::seekFraction(double f) {
    if (m_duration <= 0) return;
    seek(m_duration * qBound(0.0, f, 1.0));
}
void Player::setVolume(int v, bool final) {
    if (m_volumeFixed) return;
    v = qBound(0, v, 100);
    if (v != m_volume) { m_volume = v; emit controlsChanged(); }
    qint64 now = m_clock.elapsed();
    if (final || now - m_volSentMs >= 120) {
        if (m_roon) roonControl("volume", v); else cmd({"mixer", "volume", QString::number(v)});
        m_volSentMs = now; m_volPending = -1;
    }
    else m_volPending = v;
}
void Player::flushVolume() {
    if (m_volPending >= 0 && m_clock.elapsed() - m_volSentMs >= 120) {
        if (m_roon) roonControl("volume", m_volPending); else cmd({"mixer", "volume", QString::number(m_volPending)});
        m_volSentMs = m_clock.elapsed();
        m_volPending = -1;
    }
}
void Player::toggleMute() {
    // Lyrion's own mute (`mixer muting`): the volume is kept and comes back
    // as it was, instead of the old 0 <-> 50 jump. Explicit value rather than
    // `toggle`, so a double tap cannot race the next poll.
    if (m_volumeFixed) return;
    m_muted = !m_muted;
    emit controlsChanged();
    if (m_roon) roonControl("mute", m_muted); else cmd({"mixer", "muting", m_muted ? "1" : "0"});
}
void Player::setShuffle(int m) {
    if (m_roon) { m = m ? 1 : 0; roonControl("shuffle", m != 0); }      // Roon: on or off
    else cmd({"playlist", "shuffle", QString::number(m)});
    m_shuffle = m; emit controlsChanged();
}
void Player::setRepeat(int m) {
    if (m_roon) roonControl("repeat", m == 1 ? "one" : m == 2 ? "all" : "off");
    else cmd({"playlist", "repeat", QString::number(m)});
    m_repeat = m; emit controlsChanged();
}
void Player::cycleShuffle() { setShuffle((m_shuffle + 1) % (m_roon ? 2 : 3)); }
void Player::cycleRepeat()  { setRepeat((m_repeat + 1) % 3); }
void Player::setSleep(int s) {
    if (s < 0) s = 0;
    m_sleepSecs = s;
    cmd({"sleep", QString::number(s)});
    emit controlsChanged();
}

void Player::query(const QVariantList &params, const QJSValue &cb) {
    QJSValue f = cb;
    Api::instance()->lmsRequest(m_playerId, params, [this, f](bool ok, const QVariant &data, int) mutable {
        callJs(f, {ok, data.toMap().value("result")});
    }, 15000);
}
void Player::queryServer(const QVariantList &params, const QJSValue &cb) {
    QJSValue f = cb;
    Api::instance()->lmsRequest("", params, [this, f](bool ok, const QVariant &data, int) mutable {
        callJs(f, {ok, data.toMap().value("result")});
    }, 15000);
}

// Toglie i tag HTML e decodifica le entita' piu' comuni (lms.c strip_html)
static QString stripHtml(const QString &in) {
    QString out;
    out.reserve(in.size());
    for (int i = 0; i < in.size();) {
        QChar c = in[i];
        if (c == '<') {
            int e = in.indexOf('>', i);
            if (e < 0) break;
            QString tag = in.mid(i, e - i + 1).toLower();
            if (tag.startsWith("<br") || tag.startsWith("</p") || tag.startsWith("</div")) out += '\n';
            i = e + 1;
        } else if (c == '&') {
            static const struct { const char *e; const char *r; } ents[] = {
                {"&amp;", "&"}, {"&lt;", "<"}, {"&gt;", ">"}, {"&quot;", "\""}, {"&#39;", "'"}, {"&apos;", "'"}, {"&nbsp;", " "}};
            bool hit = false;
            for (const auto &en : ents) if (in.mid(i).startsWith(QLatin1String(en.e))) { out += QLatin1String(en.r); i += (int)strlen(en.e); hit = true; break; }
            if (!hit) { out += c; i++; }
        } else { out += c; i++; }
    }
    return out;
}

void Player::lyrics(const QJSValue &cb) {
    QVariantList params;
    // timestamps:1 keeps the LRC [mm:ss.xx] marks when the lyrics have them
    // (Lyrics.qml follows the playback with them); plain lyrics come back as before
    // artist and title go along with the track id: for a streamed track (Qobuz...)
    // the server's track object often has them empty, and the plugin then finds nothing
    if (m_id.isEmpty() && m_artist.isEmpty() && m_title.isEmpty()) { callJs(cb, {QString()}); return; }
    params = {"musicartistinfo", "lyrics"};
    if (!m_id.isEmpty()) params << "track_id:" + m_id;
    if (!m_artist.isEmpty() && !m_title.isEmpty()) params << "artist:" + m_artist << "title:" + m_title;
    else if (m_id.isEmpty()) params << "artist:" + m_artist << "title:" + m_title;
    params << "timestamps:1";
    QJSValue f = cb;
    Api::instance()->lmsRequest(m_playerId, params, [this, f](bool ok, const QVariant &data, int) mutable {
        QString text;
        if (ok) text = stripHtml(data.toMap().value("result").toMap().value("lyrics").toString());
        if (text.trimmed().isEmpty()) text.clear();
        callJs(f, {text});
    }, 15000);
}

QString Player::formatTime(double sec) const {
    // formatTime in useLyrionPlayer.js non passa mai alle ore ("72:05")
    if (sec < 0 || std::isnan(sec)) sec = 0;
    int tt = (int)sec;
    return QString("%1:%2").arg(tt / 60).arg(tt % 60, 2, 10, QChar('0'));
}
