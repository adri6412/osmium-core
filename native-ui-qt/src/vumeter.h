// vumeter — i livelli dal daemon (vu_meter_daemon.py, WebSocket :9001) e la
// molla degli aghi, con gli stessi numeri di AnalogVUMeter.jsx e vu.c:
// throttle 50 ms, soglia 2, molla k 150 / c 15 / m 0,5, angoli -36,4..+37.
//
// Espone leftDeg/rightDeg gia' pronti per `rotation` in QML. La simulazione
// gira solo mentre gli aghi si muovono: a riposo non c'e' nessun timer.
#pragma once
#include <QObject>
#include <QTcpSocket>
#include <QTimer>
#include <QElapsedTimer>
#include <QVariantList>

class VuMeter : public QObject {
    Q_OBJECT
    Q_PROPERTY(bool active READ active WRITE setActive NOTIFY activeChanged)
    // fotogrammi al secondo degli aghi: 30 come la UI Electron, ma a 4K ogni
    // fotogramma costa quattro volte tanto (la scena si ridisegna tutta anche
    // se si muovono solo gli aghi) e la scheda video non ce la fa: la' si
    // scende a 20. Lo decide Main.qml dal modo video.
    Q_PROPERTY(int hz READ hz WRITE setHz NOTIFY hzChanged)
    Q_PROPERTY(bool connected READ connected NOTIFY connectedChanged)
    Q_PROPERTY(double leftDeg READ leftDeg NOTIFY levelsChanged)
    Q_PROPERTY(double rightDeg READ rightDeg NOTIFY levelsChanged)
    Q_PROPERTY(double left READ left NOTIFY levelsChanged)      // 0..100
    Q_PROPERTY(double right READ right NOTIFY levelsChanged)
    // peak hold (0..100): the highest level of the last holdMs, then falling
    // back at `fall` levels a second; equal to left/right when disabled
    Q_PROPERTY(double peakLeft READ peakLeft NOTIFY levelsChanged)
    Q_PROPERTY(double peakRight READ peakRight NOTIFY levelsChanged)
    // The frequency bands of the daemon's last frame, as it sends them: 16
    // values 0..100 from 40 Hz to 16 kHz, raw (no smoothing: the scene that
    // draws them does its own). Empty when the daemon has none: DSD, nothing
    // playing, an older daemon, Vu not active.
    Q_PROPERTY(QVariantList spectrum READ spectrum NOTIFY spectrumChanged)
    // Per-channel spectra (left / right), same shape as `spectrum`, for scenes
    // that draw genuine L/R bars. Empty, or equal to `spectrum`, when the
    // daemon sends only the combined spectrum (mono source, older daemon).
    Q_PROPERTY(QVariantList spectrumLeft READ spectrumLeft NOTIFY spectrumChanged)
    Q_PROPERTY(QVariantList spectrumRight READ spectrumRight NOTIFY spectrumChanged)
public:
    explicit VuMeter(QObject *parent = nullptr);
    bool active() const { return m_active; }
    void setActive(bool a);
    int hz() const { return m_hz; }
    void setHz(int hz);
    bool connected() const { return m_sock.state() == QAbstractSocket::ConnectedState && m_upgraded; }
    double leftDeg() const { return deg(0); }
    double rightDeg() const { return deg(1); }
    double left() const { return m_pos[0]; }
    double right() const { return m_pos[1]; }
    double peakLeft() const { return m_hold[0]; }
    double peakRight() const { return m_hold[1]; }
    QVariantList spectrum() const { return m_spectrum; }
    QVariantList spectrumLeft() const { return m_spectrumL; }
    QVariantList spectrumRight() const { return m_spectrumR; }
    // The needle spring of the skin in use (VU skins' effects.ballistics):
    // stiffness, damping, mass; a value <= 0 keeps the default.
    Q_INVOKABLE void setBallistics(double stiffness, double damping, double mass);
    // Peak hold for the skin's peak needle: holdMs <= 0 turns it off.
    Q_INVOKABLE void setPeakHold(int holdMs, double fall);
signals:
    void hzChanged();
    void activeChanged();
    void connectedChanged();
    void levelsChanged();
    void spectrumChanged();
private:
    double deg(int n) const;
    void connectWs();
    void onRead();
    void step();
    void pong(const QByteArray &payload);
    void dropConnection(const char *why);
    void setSpectrum(const QVariantList &s);
    void setSpectrumLR(const QVariantList &l, const QVariantList &r);
    QTcpSocket m_sock;
    QByteArray m_buf;
    bool m_active = false, m_upgraded = false;
    int m_hz = 30;
    QTimer m_sim, m_reconnect, m_throttle;
    QElapsedTimer m_clock;
    qint64 m_lastStep = 0;
    double m_peak[2] = {0, 0}, m_target[2] = {0, 0}, m_pos[2] = {0, 0}, m_vel[2] = {0, 0}, m_committed[2] = {0, 0};
    double m_shown[2] = {-1000, -1000};
    double m_k, m_c, m_m;
    int m_holdMs = 0;
    double m_fall = 40;
    double m_hold[2] = {0, 0}, m_shownHold[2] = {-1000, -1000};
    qint64 m_holdUntil[2] = {0, 0};
    QVariantList m_spectrum, m_spectrumL, m_spectrumR;
};
