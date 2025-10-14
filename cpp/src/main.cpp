#include <QtCore/QThread>
#include <QtCore/QTimer>
#include <QtCore/QElapsedTimer>
#include <QtCore/QDateTime>
#include <QtCore/QFile>
#include <QtCore/QDir>
#include <QtCore/QStandardPaths>
#include <QtCore/QTextStream>
#include <QtCore/QEvent>
#include <QtCore/QCommandLineParser>
#include <QtCore/QCommandLineOption>
#include <QtCore/QList>
#include <QtGui/QPainter>
#include <QtGui/QMouseEvent>
#include <QtGui/QFont>
#include <QtGui/QResizeEvent>
#include <QtWidgets/QApplication>
#include <QtWidgets/QMainWindow>
#include <QtWidgets/QWidget>
#include <QtWidgets/QVBoxLayout>
#include <QtWidgets/QHBoxLayout>
#include <QtWidgets/QLabel>
#include <QtWidgets/QFrame>
#include <QtWidgets/QSplitter>
#include <QtWidgets/QPushButton>
#include <QtWidgets/QCheckBox>
#include <QtWidgets/QScrollArea>
#include <QtWidgets/QFileDialog>
#include <QtWidgets/QScrollBar>
#include <QtWidgets/QGraphicsDropShadowEffect>
#include <QtWidgets/QGraphicsOpacityEffect>
#include <QtCore/QPropertyAnimation>
#include <QtCore/QSequentialAnimationGroup>
#include <QtCharts/QChartView>
#include <QtCharts/QLineSeries>
#include <QtCharts/QValueAxis>
#include <QtCharts/QChart>
#include <QtSerialPort/QSerialPort>
#include <QtSerialPort/QSerialPortInfo>

#include <algorithm>
#include <chrono>
#include <deque>
#include <filesystem>
#include <numeric>
#include <optional>
#include <random>
#include <memory>
#include <vector>
#include <cmath>

namespace fs = std::filesystem;

struct DeviceConfig {
    int baudrate = 1'000'000;
    double read_timeout = 0.1;
    int expected_words = 1800 * 2;
    int data_chunk_width = 5;
    double scan_interval = 0.75;
    double trigger_interval = 1.0;
    double port_backoff_min = 0.3;
    double port_backoff_max = 3.0;
    double perf_log_interval = 10.0;
};

namespace {

fs::path desktopPath() {
    const QString desktop = QStandardPaths::writableLocation(QStandardPaths::DesktopLocation);
    if (!desktop.isEmpty()) {
        return fs::path(desktop.toStdString());
    }
    return fs::current_path();
}

fs::path defaultAutosaveDir() {
    return desktopPath() / "Breathalyzer" / "AutoSave";
}

} // namespace

struct AutoSaveConfig {
    fs::path directory = defaultAutosaveDir();
    int retention_seconds = 60 * 60 * 24;
    int max_files = 20;
    QString filename_prefix = QStringLiteral("breathalyzer_data_");
};

struct PlotConfig {
    int max_points = 2000;
    double min_y_pad = 0.05;
};

struct AppConfig {
    bool debug_metrics = false;
    bool toasts_enabled = false;
    DeviceConfig device;
    AutoSaveConfig autosave;
    PlotConfig plot;
};

static AppConfig APP_CONFIG{};

static const QColor ACCENT_BLUE {"#61afef"};
static const QColor ACCENT_GREEN{"#98c379"};
static const QColor ACCENT_ORANGE{"#e5c07b"};
static const QColor ACCENT_RED   {"#e06c75"};
static const QColor ACCENT_PURPLE{"#c678dd"};
static const QColor ACCENT_CYAN {"#56b6c2"};
static const QColor PRIMARY_TEXT{"#abb2bf"};
static const QColor SECONDARY_TEXT{"#5c6370"};
static const QColor CONTENT_BG{"#21252b"};
static const QColor CARD_BG{"#282c34"};
static const QColor APP_BG{"#1a1d23"};
static const QColor BORDER_COLOR{"#3e4451"};
static const QColor BORDER_LIGHT{"#4b5263"};

class StatusIndicator : public QWidget {
    Q_OBJECT
public:
    explicit StatusIndicator(QWidget* parent = nullptr)
        : QWidget(parent) {
        setFixedSize(32, 32);
        setAttribute(Qt::WA_TranslucentBackground);
        setSizePolicy(QSizePolicy::Fixed, QSizePolicy::Fixed);
        m_shadow = new QGraphicsDropShadowEffect(this);
        m_shadow->setOffset(0, 0);
        m_shadow->setBlurRadius(24);
        m_shadow->setColor(SECONDARY_TEXT);
        setGraphicsEffect(m_shadow);

        m_pulseUp = new QPropertyAnimation(m_shadow, "blurRadius", this);
        m_pulseUp->setStartValue(16);
        m_pulseUp->setEndValue(36);
        m_pulseUp->setDuration(140);
        m_pulseUp->setEasingCurve(QEasingCurve::OutCubic);
        m_pulseDown = new QPropertyAnimation(m_shadow, "blurRadius", this);
        m_pulseDown->setStartValue(36);
        m_pulseDown->setEndValue(24);
        m_pulseDown->setDuration(240);
        m_pulseDown->setEasingCurve(QEasingCurve::OutCubic);
        m_pulseGroup = new QSequentialAnimationGroup(this);
        m_pulseGroup->addAnimation(m_pulseUp);
        m_pulseGroup->addAnimation(m_pulseDown);
    }

    void setStatus(const QString& colorName) {
        const QColor color = colorForName(colorName);
        m_color = color;
        m_shadow->setColor(color);
        if (m_pulseGroup->state() == QAbstractAnimation::Running) {
            m_pulseGroup->stop();
        }
        m_pulseGroup->start();
        update();
    }

protected:
    void paintEvent(QPaintEvent*) override {
        QPainter painter(this);
        painter.setRenderHint(QPainter::Antialiasing, true);
        painter.setBrush(m_color);
        painter.setPen(Qt::NoPen);
        const int diameter = std::min(width(), height()) - 4;
        const int x = (width() - diameter) / 2;
        const int y = (height() - diameter) / 2;
        painter.drawEllipse(x, y, diameter, diameter);
    }

private:
    QColor colorForName(const QString& name) const {
        if (name == "orange") return ACCENT_ORANGE;
        if (name == "green") return ACCENT_GREEN;
        if (name == "red") return ACCENT_RED;
        if (name == "blue") return ACCENT_BLUE;
        if (name == "purple") return ACCENT_PURPLE;
        return SECONDARY_TEXT;
    }

    QColor m_color = SECONDARY_TEXT;
    QGraphicsDropShadowEffect* m_shadow = nullptr;
    QPropertyAnimation* m_pulseUp = nullptr;
    QPropertyAnimation* m_pulseDown = nullptr;
    QSequentialAnimationGroup* m_pulseGroup = nullptr;
};

class DeviceWorker : public QThread {
    Q_OBJECT
public:
    explicit DeviceWorker(QObject* parent = nullptr)
        : QThread(parent) {}

    void stop() {
        m_running = false;
        if (m_serial) {
            m_serial->close();
        }
    }

signals:
    void statusUpdate(const QString& text, const QString& color);
    void dataReceived(const QVector<double>& data);
    void logMessage(const QString& text, const QString& color);

protected:
    void run() override {
        auto cfg = APP_CONFIG.device;
        QString lastPort;
        while (m_running) {
            const QString portName = autoDetectPort();
            if (portName.isEmpty()) {
                if (!lastPort.isEmpty()) {
                    emit logMessage("Device disconnected", "red");
                    lastPort.clear();
                    if (m_serial) {
                        m_serial->close();
                        m_serial.reset();
                    }
                }
                emit statusUpdate("Scanning for device...", "orange");
                msleep(2000);
                continue;
            }

            if (lastPort != portName) {
                emit logMessage(QStringLiteral("Device found at %1").arg(portName), "green");
                emit statusUpdate("Initializing device...", "blue");
                lastPort = portName;
                setupSerial(portName, cfg.baudrate);
                if (!m_serial || !m_serial->isOpen()) {
                    emit statusUpdate("Connection error", "red");
                    msleep(2000);
                    continue;
                }
            }

            if (!m_serial || !m_serial->isOpen()) {
                msleep(500);
                continue;
            }

            if (!m_waitingLogged) {
                emit statusUpdate(" Waiting for button press...", "blue");
                emit logMessage("Sending trigger character...", "info");
                m_serial->write(",");
                m_serial->flush();
                m_waitingLogged = true;
                m_lastTrigger.restart();
            }

            if (!m_serial->waitForReadyRead(static_cast<int>(cfg.read_timeout * 1000))) {
                if (m_lastTrigger.elapsed() > cfg.trigger_interval * 1000) {
                    m_serial->write(",");
                    m_serial->flush();
                    m_lastTrigger.restart();
                }
                continue;
            }

            const QByteArray lineBytes = m_serial->readLine();
            if (lineBytes.isEmpty()) {
                continue;
            }

            const QString lineStr = QString::fromLatin1(lineBytes).trimmed();
            emit logMessage(QStringLiteral("Received data: %1 characters").arg(lineStr.size()), "info");
            if (lineStr.size() < 10) {
                emit logMessage("Data too short, ignoring", "orange");
                m_waitingLogged = false;
                continue;
            }

            emit statusUpdate("Processing data...", "purple");
            const auto parsed = parseSerialData(lineStr, cfg.expected_words, cfg.data_chunk_width);
            if (!parsed.isEmpty()) {
                emit logMessage(QStringLiteral("Successfully parsed %1 data points").arg(parsed.size()), "green");
                emit dataReceived(parsed);
                emit statusUpdate("Data processed successfully", "green");
                m_waitingLogged = false;
            } else {
                emit logMessage("Failed to parse valid data", "red");
                emit statusUpdate("Data format error", "red");
                m_waitingLogged = false;
            }
        }

        if (m_serial) {
            m_serial->close();
        }
    }

private:
    QString autoDetectPort() {
        for (const QSerialPortInfo& info : QSerialPortInfo::availablePorts()) {
            if ((info.vendorIdentifier() == 0x1A86 && info.productIdentifier() == 0x7523) || info.description().toLower().contains("ch340")) {
                return info.portName();
            }
        }
        return {};
    }

    void setupSerial(const QString& port, int baudrate) {
        if (!m_serial) {
            m_serial = std::make_unique<QSerialPort>();
        }
        if (m_serial->isOpen()) {
            m_serial->close();
        }
        m_serial->setPortName(port);
        m_serial->setBaudRate(baudrate);
        m_serial->setParity(QSerialPort::NoParity);
        m_serial->setStopBits(QSerialPort::OneStop);
        m_serial->setDataBits(QSerialPort::Data8);
        if (!m_serial->open(QIODevice::ReadWrite)) {
            emit logMessage(QStringLiteral("Failed to open port: %1").arg(m_serial->errorString()), "red");
        } else {
            emit logMessage("Port opened successfully", "info");
        }
    }

    QVector<double> parseSerialData(const QString& payload, int expectedWords, int chunkWidth) {
        QVector<double> values;
        const int firstComma = payload.indexOf(',');
        if (firstComma < 0) {
            emit logMessage("Error: Comma not found in data", "red");
            return values;
        }

        int idx = firstComma + 1;
        const int length = payload.size();
        values.reserve(expectedWords);

        for (int i = 0; i < expectedWords && idx < length; ++i) {
            const int endIdx = std::min(idx + chunkWidth, length);
            const QString chunk = payload.mid(idx, endIdx - idx).trimmed();
            if (!chunk.isEmpty()) {
                bool ok = false;
                const double value = chunk.toDouble(&ok);
                if (ok) {
                    values.push_back(value);
                } else {
                    emit logMessage(QStringLiteral("Warning: Could not convert chunk '%1' to number").arg(chunk), "orange");
                }
            }
            idx = endIdx;
        }

        return values;
    }

    bool m_running = true;
    bool m_waitingLogged = false;
    std::unique_ptr<QSerialPort> m_serial;
    QElapsedTimer m_lastTrigger;
};

class PlotWidget : public QWidget {
    Q_OBJECT
public:
    explicit PlotWidget(QWidget* parent = nullptr)
        : QWidget(parent) {
        auto* layout = new QVBoxLayout(this);
        layout->setContentsMargins(0, 0, 0, 0);

        m_series = new QtCharts::QLineSeries(this);
        m_series->setColor(ACCENT_CYAN);
        m_series->setUseOpenGL(true);

        m_smoothSeries = new QtCharts::QLineSeries(this);
        m_smoothSeries->setColor(ACCENT_ORANGE);
        m_smoothSeries->setUseOpenGL(true);

        m_chart = new QtCharts::QChart();
        m_chart->legend()->hide();
        m_chart->setBackgroundBrush(CARD_BG);
        m_chart->addSeries(m_series);
        m_chart->createDefaultAxes();
        m_axisX = new QtCharts::QValueAxis();
        m_axisY = new QtCharts::QValueAxis();
        m_axisX->setGridLineColor(BORDER_COLOR);
        m_axisY->setGridLineColor(BORDER_COLOR);
        m_axisX->setLabelsColor(SECONDARY_TEXT);
        m_axisY->setLabelsColor(SECONDARY_TEXT);
        m_axisX->setTitleText("Sample Index");
        m_axisY->setTitleText("Signal Value");
        m_chart->setTitle("Breathalyzer Signal Output");
        m_chart->setTitleBrush(PRIMARY_TEXT);
        m_chart->addAxis(m_axisX, Qt::AlignBottom);
        m_chart->addAxis(m_axisY, Qt::AlignLeft);
        m_series->attachAxis(m_axisX);
        m_series->attachAxis(m_axisY);
        m_smoothSeries->attachAxis(m_axisX);
        m_smoothSeries->attachAxis(m_axisY);
        m_chart->setBackgroundRoundness(0);

        m_chartView = new QtCharts::QChartView(m_chart);
        m_chartView->setRenderHint(QPainter::Antialiasing);
        m_chartView->setStyleSheet(QStringLiteral("background-color: %1; border: none;").arg(CARD_BG.name()));
        layout->addWidget(m_chartView);

        m_cursorLabel = new QLabel(this);
        m_cursorLabel->setAlignment(Qt::AlignRight);
        m_cursorLabel->setStyleSheet(QStringLiteral("color: %1; padding: 4px 8px; background-color: %2; border-top: 1px solid %3;")
                                         .arg(SECONDARY_TEXT.name(), CONTENT_BG.name(), BORDER_COLOR.name()));
        layout->addWidget(m_cursorLabel);

        m_chartView->setMouseTracking(true);
        m_chartView->viewport()->installEventFilter(this);
    }

    void setSmoothingEnabled(bool enabled) {
        m_showSmoothing = enabled;
        m_smoothSeries->setVisible(enabled);
        if (!enabled) {
            m_smoothSeries->clear();
        }
    }

    void updatePlot(const QVector<double>& data) {
        if (data.isEmpty()) {
            m_series->clear();
            m_smoothSeries->clear();
            m_axisX->setRange(0.0, 1.0);
            m_axisY->setRange(-1.0, 1.0);
            m_cursorLabel->setText("No data");
            return;
        }

        const auto& cfg = APP_CONFIG.plot;
        const int count = std::min(data.size(), cfg.max_points);
        QVector<QPointF> points;
        points.reserve(count);
        for (int i = 0; i < count; ++i) {
            points.append(QPointF(i, data[i]));
        }
        m_series->replace(points);

        const auto [minIt, maxIt] = std::minmax_element(data.constBegin(), data.constBegin() + count);
        double minVal = *minIt;
        double maxVal = *maxIt;
        if (minVal == maxVal) {
            const double pad = std::max(std::abs(minVal) * cfg.min_y_pad, 1.0);
            minVal -= pad;
            maxVal += pad;
        } else {
            const double pad = (maxVal - minVal) * cfg.min_y_pad;
            minVal -= pad;
            maxVal += pad;
        }
        m_axisX->setRange(0.0, count - 1.0);
        m_axisY->setRange(minVal, maxVal);

        m_fullData = data;
        if (m_showSmoothing && data.size() >= m_smoothWindow) {
            QVector<QPointF> smoothPoints;
            smoothPoints.reserve(count);
            QVector<double> smoothed(data.size(), 0.0);
            for (int i = 0; i < data.size(); ++i) {
                double acc = 0.0;
                int samples = 0;
                for (int j = -m_smoothWindow / 2; j <= m_smoothWindow / 2; ++j) {
                    const int idx = std::clamp(i + j, 0, data.size() - 1);
                    acc += data[idx];
                    ++samples;
                }
                smoothed[i] = acc / std::max(1, samples);
            }
            for (int i = 0; i < count; ++i) {
                smoothPoints.append(QPointF(i, smoothed[i]));
            }
            m_smoothSeries->replace(smoothPoints);
        }
    }

protected:
    bool eventFilter(QObject* watched, QEvent* event) override {
        if (watched == m_chartView->viewport() && event->type() == QEvent::MouseMove) {
            const auto mouseEvent = static_cast<QMouseEvent*>(event);
            const QPointF chartPos = m_chartView->mapToScene(mouseEvent->pos());
            const QPointF value = m_chart->mapToValue(chartPos, m_series);
            if (!m_fullData.isEmpty()) {
                const int index = std::clamp(static_cast<int>(std::round(value.x())), 0, m_fullData.size() - 1);
                const double y = m_fullData[index];
                m_cursorLabel->setText(QStringLiteral("Index: %1 | Value: %2").arg(index).arg(y, 0, 'f', 3));
            }
            return true;
        }
        return QWidget::eventFilter(watched, event);
    }

private:
    QtCharts::QChartView* m_chartView = nullptr;
    QtCharts::QChart* m_chart = nullptr;
    QtCharts::QLineSeries* m_series = nullptr;
    QtCharts::QLineSeries* m_smoothSeries = nullptr;
    QtCharts::QValueAxis* m_axisX = nullptr;
    QtCharts::QValueAxis* m_axisY = nullptr;
    QLabel* m_cursorLabel = nullptr;
    QVector<double> m_fullData;
    bool m_showSmoothing = false;
    int m_smoothWindow = 25;
};

class MainWindow : public QMainWindow {
    Q_OBJECT
public:
    explicit MainWindow(QWidget* parent = nullptr)
        : QMainWindow(parent) {
        setWindowTitle("Breathalyzer Calibration Utility");
        resize(420, 720);
        setMinimumHeight(640);

        auto central = new QWidget(this);
        auto mainLayout = new QHBoxLayout(central);
        mainLayout->setContentsMargins(0, 0, 0, 0);
        mainLayout->setSpacing(0);
        setCentralWidget(central);

        auto splitter = new QSplitter(Qt::Horizontal, central);
        splitter->setStyleSheet(QStringLiteral("QSplitter::handle { background-color: %1; width: 1px; }").arg(BORDER_COLOR.name()));
        mainLayout->addWidget(splitter);
        m_splitter = splitter;

        m_leftPanel = new QWidget(splitter);
        m_leftPanel->setStyleSheet(QStringLiteral("background-color: %1;").arg(CONTENT_BG.name()));
        auto leftLayout = new QVBoxLayout(m_leftPanel);
        leftLayout->setContentsMargins(24, 24, 24, 24);
        leftLayout->setSpacing(16);

        auto statusRow = new QHBoxLayout();
        m_statusIndicator = new StatusIndicator();
        statusRow->addWidget(m_statusIndicator);
        m_statusLabel = new QLabel("Scanning for device...");
        m_statusLabel->setStyleSheet(QStringLiteral("color: %1; font-size: 14px; font-weight: 600;").arg(PRIMARY_TEXT.name()));
        statusRow->addWidget(m_statusLabel, 1);
        leftLayout->addLayout(statusRow);

        m_plotWidget = new PlotWidget();
        auto plotCard = new QFrame();
        plotCard->setFrameShape(QFrame::StyledPanel);
        plotCard->setStyleSheet(QStringLiteral("QFrame { background-color: %1; border: 1px solid %2; border-radius: 12px; }")
                                    .arg(CARD_BG.name(), BORDER_COLOR.name()));
        auto plotLayout = new QVBoxLayout(plotCard);
        plotLayout->setContentsMargins(12, 12, 12, 12);
        plotLayout->addWidget(m_plotWidget);
        leftLayout->addWidget(plotCard, 1);

        auto smoothingRow = new QHBoxLayout();
        m_smoothingCheck = new QCheckBox("Enable smoothing overlay");
        m_smoothingCheck->setStyleSheet(QStringLiteral("color: %1;").arg(PRIMARY_TEXT.name()));
        smoothingRow->addWidget(m_smoothingCheck);
        smoothingRow->addStretch();
        leftLayout->addLayout(smoothingRow);

        splitter->addWidget(m_leftPanel);

        m_rightPanel = new QWidget(splitter);
        m_rightPanel->setStyleSheet(QStringLiteral("background-color: %1;").arg(APP_BG.name()));
        m_rightPanelEffect = new QGraphicsOpacityEffect(m_rightPanel);
        m_rightPanelEffect->setOpacity(0.0);
        m_rightPanel->setGraphicsEffect(m_rightPanelEffect);
        m_rightPanel->setVisible(false);
        m_rightPanel->setMinimumWidth(320);

        auto rightLayout = new QVBoxLayout(m_rightPanel);
        rightLayout->setContentsMargins(24, 24, 24, 24);
        rightLayout->setSpacing(12);

        auto logTitle = new QLabel("Live Log");
        logTitle->setStyleSheet(QStringLiteral("color: %1; font-size: 12pt; font-weight: bold;").arg(PRIMARY_TEXT.name()));
        rightLayout->addWidget(logTitle);

        m_logArea = new QScrollArea();
        m_logArea->setWidgetResizable(true);
        m_logArea->setStyleSheet(QStringLiteral("QScrollArea { background-color: %1; border: 1px solid %2; border-radius: 10px; }")
                                     .arg(CONTENT_BG.name(), BORDER_COLOR.name()));
        m_logContainer = new QWidget();
        m_logLayout = new QVBoxLayout(m_logContainer);
        m_logLayout->setAlignment(Qt::AlignTop);
        m_logArea->setWidget(m_logContainer);
        rightLayout->addWidget(m_logArea, 1);

        auto buttonRow = new QHBoxLayout();
        m_saveButton = new QPushButton("Export CSV");
        m_saveButton->setStyleSheet(QStringLiteral("QPushButton { background-color: %1; color: %2; padding: 8px 16px; border-radius: 8px; } QPushButton:hover { background-color: %3; }")
                                        .arg(ACCENT_BLUE.name(), QColor("white").name(), ACCENT_PURPLE.name()));
        m_saveButton->setEnabled(false);
        buttonRow->addWidget(m_saveButton);
        buttonRow->addStretch();
        rightLayout->addLayout(buttonRow);

        splitter->addWidget(m_rightPanel);
        splitter->setStretchFactor(0, 3);
        splitter->setStretchFactor(1, 2);

        m_worker = new DeviceWorker(this);
        connect(m_worker, &DeviceWorker::statusUpdate, this, &MainWindow::onStatusUpdate, Qt::QueuedConnection);
        connect(m_worker, &DeviceWorker::dataReceived, this, &MainWindow::onDataReceived, Qt::QueuedConnection);
        connect(m_worker, &DeviceWorker::logMessage, this, &MainWindow::appendLog, Qt::QueuedConnection);
        m_worker->start();

        connect(m_smoothingCheck, &QCheckBox::toggled, m_plotWidget, &PlotWidget::setSmoothingEnabled);
        connect(m_saveButton, &QPushButton::clicked, this, &MainWindow::exportCsv);

        appendLog("Application started", "info");

        m_toastTimer = new QTimer(this);
        m_toastTimer->setSingleShot(true);
        connect(m_toastTimer, &QTimer::timeout, this, &MainWindow::hideToast);

        m_logWindowStart = std::chrono::steady_clock::now();
    }

    ~MainWindow() override {
        if (m_worker && m_worker->isRunning()) {
            m_worker->stop();
            m_worker->wait(2000);
        }
    }

protected:
    void resizeEvent(QResizeEvent* event) override {
        QMainWindow::resizeEvent(event);
        repositionToast();
    }

private slots:
    void onStatusUpdate(const QString& text, const QString& color) {
        m_statusLabel->setText(text);
        m_statusIndicator->setStatus(color);
    }

    void onDataReceived(const QVector<double>& data) {
        const auto start = std::chrono::steady_clock::now();

        if (!m_plotVisible) {
            revealPlotPanel();
        }

        m_latestData = data;
        m_plotWidget->updatePlot(data);
        m_saveButton->setEnabled(!data.isEmpty());
        autoSave(data);

        if (APP_CONFIG.debug_metrics) {
            const auto end = std::chrono::steady_clock::now();
            const double duration = std::chrono::duration<double>(end - start).count();
            m_uiDurations.push_back(duration);
            constexpr std::size_t kMaxSamples = 60;
            if (m_uiDurations.size() > kMaxSamples) {
                m_uiDurations.pop_front();
            }
            if (APP_CONFIG.toasts_enabled && m_uiDurations.size() == kMaxSamples) {
                const double avg = std::accumulate(m_uiDurations.begin(), m_uiDurations.end(), 0.0) / m_uiDurations.size();
                showToast(QStringLiteral("UI refresh %1 ms").arg(avg * 1000.0, 0, 'f', 1), ACCENT_GREEN);
            }
        }
    }

    void exportCsv() {
        if (m_latestData.isEmpty()) {
            return;
        }
        const QString defaultPath = QString::fromStdString(APP_CONFIG.autosave.directory.string());
        const QString fileName = QFileDialog::getSaveFileName(this, "Export CSV", defaultPath, "CSV Files (*.csv)");
        if (fileName.isEmpty()) {
            return;
        }
        QFile file(fileName);
        if (!file.open(QIODevice::WriteOnly | QIODevice::Text)) {
            appendLog(QStringLiteral("Failed to save file: %1").arg(file.errorString()), "red");
            return;
        }
        QTextStream out(&file);
        for (double value : m_latestData) {
            out << QString::number(value, 'f', 6) << '\n';
        }
        appendLog(QStringLiteral("File saved: %1").arg(fileName), "green");
    }

    void appendLog(const QString& text, const QString& color) {
        ++m_logCountTotal;
        ++m_logWindowCount;

        const QString timestamp = QDateTime::currentDateTime().toString("hh:mm:ss");
        const QString badge = color.toUpper();
        const QColor badgeColor = colorForToken(color);
        const QString html = QStringLiteral(
                                  "<span style=\"color:%1; font-size: 9pt;\">%2</span> "
                                  "<span style=\"color:%3; font-weight:600;\">[%4]</span> "
                                  "<span style=\"color:%5;\">%6</span>")
                                  .arg(SECONDARY_TEXT.name(), timestamp, badgeColor.name(), badge,
                                       PRIMARY_TEXT.name(), text.toHtmlEscaped());

        auto label = new QLabel();
        label->setWordWrap(true);
        label->setTextFormat(Qt::RichText);
        label->setText(html);
        label->setStyleSheet(QStringLiteral(
            "padding: 6px 8px; background-color: %1; border-radius: 6px; border-left: 3px solid %2;")
                                 .arg(CONTENT_BG.name(), badgeColor.name()));
        m_logLayout->addWidget(label);
        m_logLabels.push_back(label);
        constexpr int kMaxNotifications = 120;
        while (static_cast<int>(m_logLabels.size()) > kMaxNotifications) {
            QLabel* oldest = m_logLabels.front();
            m_logLabels.pop_front();
            m_logLayout->removeWidget(oldest);
            oldest->deleteLater();
        }

        QTimer::singleShot(0, this, [this]() {
            m_logArea->verticalScrollBar()->setValue(m_logArea->verticalScrollBar()->maximum());
        });

        const auto now = std::chrono::steady_clock::now();
        if (APP_CONFIG.debug_metrics) {
            const auto elapsed = now - m_logWindowStart;
            if (elapsed >= std::chrono::seconds(15)) {
                const double seconds = std::chrono::duration<double>(elapsed).count();
                const double rate = seconds > 0.0 ? m_logWindowCount / seconds : 0.0;
                m_logWindowStart = now;
                m_logWindowCount = 0;
                if (APP_CONFIG.toasts_enabled) {
                    showToast(QStringLiteral("Log rate %1/s (total %2)")
                                  .arg(rate, 0, 'f', 2)
                                  .arg(m_logCountTotal),
                              ACCENT_BLUE);
                }
            }
        }

        if (APP_CONFIG.toasts_enabled && (color == "red" || color == "orange")) {
            showToast(text, colorForToken(color));
        }
    }

private:
    void revealPlotPanel() {
        if (m_plotVisible) {
            return;
        }
        m_plotVisible = true;
        m_rightPanel->setVisible(true);
        if (width() < 900) {
            resize(900, height());
        }
        if (m_rightPanelEffect) {
            m_rightPanelEffect->setOpacity(1.0);
        }
        if (m_splitter) {
            const int total = std::max(1, m_splitter->width());
            const int right = std::max(320, static_cast<int>(total * 0.45));
            const int left = std::max(300, total - right);
            QList<int> sizes;
            sizes << left << right;
            m_splitter->setSizes(sizes);
        }
    }

    QColor colorForToken(const QString& token) const {
        if (token == "red") return ACCENT_RED;
        if (token == "orange") return ACCENT_ORANGE;
        if (token == "green") return ACCENT_GREEN;
        if (token == "blue") return ACCENT_BLUE;
        if (token == "purple") return ACCENT_PURPLE;
        if (token == "info") return PRIMARY_TEXT;
        if (token == "debug") return SECONDARY_TEXT;
        return PRIMARY_TEXT;
    }

    void autoSave(const QVector<double>& data) {
        if (data.isEmpty()) {
            return;
        }

        fs::path preferred = APP_CONFIG.autosave.directory.empty() ? defaultAutosaveDir() : APP_CONFIG.autosave.directory;
        std::error_code ec;
        fs::create_directories(preferred, ec);
        fs::path targetDir = preferred;
        if (ec) {
            targetDir = desktopPath();
            ec.clear();
            fs::create_directories(targetDir, ec);
        }
        if (ec) {
            appendLog(QStringLiteral("Auto-save error: %1").arg(QString::fromStdString(ec.message())), "red");
            return;
        }

        const auto now = QDateTime::currentDateTime();
        const QString timestamp = now.toString("yyyyMMdd_hhmmss");
        const QString suffix = QStringLiteral("_%1").arg(now.toMSecsSinceEpoch() % 1000, 3, 10, QLatin1Char('0'));
        const QString filename = QStringLiteral("%1%2%3.txt")
                                     .arg(APP_CONFIG.autosave.filename_prefix)
                                     .arg(timestamp)
                                     .arg(suffix);
        const fs::path filePath = targetDir / filename.toStdString();

        QFile file(QString::fromStdString(filePath.string()));
        if (!file.open(QIODevice::WriteOnly | QIODevice::Text)) {
            appendLog(QStringLiteral("Auto-save failed: %1").arg(file.errorString()), "red");
            return;
        }

        QTextStream out(&file);
        for (double value : data) {
            out << QString::number(value, 'f', 6) << '\n';
        }

        if (targetDir != preferred) {
            appendLog(QStringLiteral("Auto-save directory unavailable; saved to Desktop"), "orange");
        }
        appendLog(QStringLiteral("Data auto-saved: %1").arg(QString::fromStdString(filePath.filename().string())), "info");
        pruneAutoSave(targetDir);
    }

    void pruneAutoSave(const fs::path& dir) {
        std::error_code iterEc;
        if (!fs::exists(dir, iterEc) || iterEc) {
            return;
        }

        std::vector<fs::directory_entry> entries;
        for (const auto& entry : fs::directory_iterator(dir, iterEc)) {
            if (iterEc) {
                break;
            }
            if (entry.is_regular_file()) {
                entries.push_back(entry);
            }
        }
        if (iterEc || entries.empty()) {
            return;
        }

        std::sort(entries.begin(), entries.end(), [](const auto& a, const auto& b) {
            return a.last_write_time() > b.last_write_time();
        });

        const auto maxFiles = APP_CONFIG.autosave.max_files;
        const auto retention = std::chrono::seconds(APP_CONFIG.autosave.retention_seconds);
        const auto now = std::chrono::system_clock::now();

        std::vector<fs::directory_entry> retained;
        retained.reserve(entries.size());
        for (const auto& entry : entries) {
            bool shouldKeep = true;
            if (retention.count() > 0) {
                const auto fileTime = entry.last_write_time();
#if defined(__cpp_lib_chrono) && __cpp_lib_chrono >= 201907L
                const auto sysTime = std::chrono::clock_cast<std::chrono::system_clock>(fileTime);
#else
                const auto sysTime = std::chrono::system_clock::now() - (fs::file_time_type::clock::now() - fileTime);
#endif
                if (now - sysTime > retention) {
                    std::error_code removeEc;
                    fs::remove(entry.path(), removeEc);
                    shouldKeep = false;
                }
            }
            if (shouldKeep) {
                retained.push_back(entry);
            }
        }

        if (maxFiles > 0 && retained.size() > static_cast<std::size_t>(maxFiles)) {
            for (std::size_t i = maxFiles; i < retained.size(); ++i) {
                std::error_code removeEc;
                fs::remove(retained[i].path(), removeEc);
            }
        }
    }

    void showToast(const QString& message, const QColor& color) {
        if (!APP_CONFIG.toasts_enabled || message.isEmpty()) {
            return;
        }
        if (!m_toastLabel) {
            m_toastLabel = new QLabel(m_leftPanel);
            m_toastLabel->setAttribute(Qt::WA_TranslucentBackground);
            m_toastLabel->setWordWrap(true);
            m_toastLabel->setAlignment(Qt::AlignCenter);
        }
        const QString style = QStringLiteral(
            "background-color: rgba(30, 30, 30, 185); color: white; border-radius: 6px; padding: 8px 16px; font-size: 10pt; letter-spacing: 0.4px;");
        m_toastLabel->setStyleSheet(style);
        const QString htmlText = QStringLiteral("<span style=\"font-weight:bold;color:%1\">%2</span>")
                                     .arg(color.name(), message.toHtmlEscaped());
        m_toastLabel->setText(htmlText);
        m_toastLabel->setMaximumWidth(std::max(160, m_leftPanel->width() - 32));
        m_toastLabel->adjustSize();
        repositionToast();
        m_toastLabel->show();
        m_toastLabel->raise();
        m_toastTimer->start(2200);
    }

    void hideToast() {
        if (m_toastLabel) {
            m_toastLabel->hide();
        }
    }

    void repositionToast() {
        if (!m_toastLabel || !m_toastLabel->isVisible()) {
            return;
        }
        const int maxWidth = std::max(160, m_leftPanel->width() - 32);
        m_toastLabel->setMaximumWidth(maxWidth);
        m_toastLabel->adjustSize();
        const int x = m_leftPanel->width() - m_toastLabel->width() - 24;
        const int y = 24;
        m_toastLabel->move(x, y);
    }

    StatusIndicator* m_statusIndicator = nullptr;
    QLabel* m_statusLabel = nullptr;
    PlotWidget* m_plotWidget = nullptr;
    QCheckBox* m_smoothingCheck = nullptr;
    QScrollArea* m_logArea = nullptr;
    QWidget* m_logContainer = nullptr;
    QVBoxLayout* m_logLayout = nullptr;
    QPushButton* m_saveButton = nullptr;
    DeviceWorker* m_worker = nullptr;
    QVector<double> m_latestData;
    QWidget* m_leftPanel = nullptr;
    QWidget* m_rightPanel = nullptr;
    QGraphicsOpacityEffect* m_rightPanelEffect = nullptr;
    QSplitter* m_splitter = nullptr;
    bool m_plotVisible = false;
    std::deque<QLabel*> m_logLabels;
    std::deque<double> m_uiDurations;
    std::chrono::steady_clock::time_point m_logWindowStart;
    int m_logWindowCount = 0;
    int m_logCountTotal = 0;
    QLabel* m_toastLabel = nullptr;
    QTimer* m_toastTimer = nullptr;
};

int main(int argc, char* argv[]) {
    QApplication app(argc, argv);
    QApplication::setOrganizationName("SEVENSHOP");
    QApplication::setApplicationName("BreathalyzerCalibration");

    QCommandLineParser parser;
    parser.setApplicationDescription(QStringLiteral("Breathalyzer Calibration Utility"));
    parser.addHelpOption();
    QCommandLineOption debugOption(QStringList() << "-d" << "--debug", QStringLiteral("Enable verbose debug metrics"));
    parser.addOption(debugOption);
    QCommandLineOption toastOption(QStringLiteral("--enable-toasts"), QStringLiteral("Enable popup toasts"));
    parser.addOption(toastOption);
    QCommandLineOption retentionOption(QStringLiteral("--autosave-retention"),
                                       QStringLiteral("Keep auto-save files for this many seconds"),
                                       QStringLiteral("seconds"));
    parser.addOption(retentionOption);
    QCommandLineOption maxFileOption(QStringLiteral("--autosave-max-files"),
                                     QStringLiteral("Maximum number of auto-save files to retain"),
                                     QStringLiteral("count"));
    parser.addOption(maxFileOption);
    QCommandLineOption plotMaxOption(QStringLiteral("--plot-max-points"),
                                     QStringLiteral("Maximum number of data points to render"),
                                     QStringLiteral("count"));
    parser.addOption(plotMaxOption);

    parser.process(app);

    if (parser.isSet(debugOption)) {
        APP_CONFIG.debug_metrics = true;
    }
    if (parser.isSet(toastOption)) {
        APP_CONFIG.toasts_enabled = true;
    }
    if (parser.isSet(retentionOption)) {
        bool ok = false;
        const int value = parser.value(retentionOption).toInt(&ok);
        if (ok && value > 0) {
            APP_CONFIG.autosave.retention_seconds = value;
        }
    }
    if (parser.isSet(maxFileOption)) {
        bool ok = false;
        const int value = parser.value(maxFileOption).toInt(&ok);
        if (ok && value > 0) {
            APP_CONFIG.autosave.max_files = value;
        }
    }
    if (parser.isSet(plotMaxOption)) {
        bool ok = false;
        const int value = parser.value(plotMaxOption).toInt(&ok);
        if (ok && value > 0) {
            APP_CONFIG.plot.max_points = value;
        }
    }

    QApplication::setStyle(QStringLiteral("Fusion"));
    QApplication::setFont(QFont(QStringLiteral("Segoe UI"), 10));

    MainWindow window;
    window.show();
    return app.exec();
}

#include "main.moc"
