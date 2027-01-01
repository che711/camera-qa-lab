#pragma once
// The boundary between the screen (main.cpp) and the network (net.cpp).
// Only the main loop touches the display, while the HTTP server lives in its own task: it passes commands to the
// loop and reads the state. So the network answers even when the screen is busy.
#include <Arduino.h>
#include <Preferences.h>

#include <atomic>

extern Preferences prefs;

// ---------------- screen: main.cpp: main.cpp ----------------

enum class Screen : uint8_t { Menu, Measure, Picture, Coco, Service, Calibrate, Scene, Guard };
static const char* const SCREEN_NAMES[] = {"menu", "measure", "picture", "coco", "service", "calibrate",
                                           "scene", "guard"};

static const char* const PICTURES[] = {"red", "green", "blue", "white", "black", "bars", "gradients", "grid",
                                       "tags"};
static const int PICTURE_COUNT = sizeof PICTURES / sizeof PICTURES[0];
static const int SENT_PICTURE = -1;  // number of the picture sent over the network (keepSent)

enum class SdTest : uint8_t { None, Running, Ok, Failed };
static const char* const SD_TEST_NAMES[] = {"none", "running", "ok", "failed"};

Screen screenNow();
int pictureNow();                  // number of the picture while Screen::Picture, Coco or Scene is open
const char* pictureName(int i);    // below PICTURE_COUNT from PICTURES, above it the COCO pictures
bool pictureOk();                  // the last JPEG was read and drawn
SdTest sdTestState();
const char* sdTestReport();  // read it only when no test is running

// Commands from the network. false: the screen loop is busy (a card test is running); the command is carried out when it is free.
bool showScreen(Screen screen, int picture = 0);
bool startSdTest();
void requestRestart();

void setBacklight(int percent);  // 1…100, takes effect right away, is remembered by itself
int backlight();

// Screen::Coco shows the COCO pictures in a loop, each for this many seconds.
static const int COCO_INTERVAL_MAX = 3600;
void setCocoInterval(int seconds);  // 1…COCO_INTERVAL_MAX, takes effect right away, is remembered by itself
int cocoInterval();

// The scene: a figure moves over the last picture that was sent (scene.h). Times are by the board clock, 0: not yet.
struct Move {
  bool placed;     // x0, y0 are given; otherwise it goes on from where it stands now
  int x0, y0, x, y;
  uint32_t ms;     // how long the way takes, 0: it is there at once
};
struct SceneState {
  uint32_t move;   // number of the move since the scene was opened, 0: nothing has moved yet
  bool moving;
  int x, y;
  int64_t startedUs, finishedUs;  // the first and the last frame of this move are on the screen
  int64_t enteredUs, leftUs;      // the camera can see a part of the figure; the figure is out of its sight again
  uint32_t frames, drawUs;        // of this move: how many and the longest redraw
};
struct Figure;
Figure* readFigure(const uint8_t* png, size_t size);  // nullptr: not a PNG or too big
bool setFigure(Figure* f);      // takes over the figure, even if the answer is false: the screen loop is busy
bool moveFigure(const Move& m);  // opens the scene; returns when the first frame is on the screen. false: busy or failed
SceneState sceneState();

// Screen::Guard checks a camera that is on guard: an empty room, after a pause somebody walks through it, then the next room,
// and after the last one darkness, where only the signal of the motion sensor says that somebody is there.
static const int GUARD_INTERVAL_MIN = 1, GUARD_INTERVAL_MAX = 3600;
void setGuardInterval(int seconds);  // the pause; takes effect right away, is remembered by itself
int guardInterval();
struct GuardState {
  int scene;       // number in the pack, guardScenes(): darkness
  bool here;       // somebody is walking now
  uint32_t nextMs;  // until somebody comes in; 0 if they are here or have just left
  uint32_t pack;   // guardPack() these numbers are about
  bool repeat;     // this scene comes again and again, otherwise all of them in turn
};
GuardState guardState();  // while Screen::Guard is open and there are scenes
// Opens the scene, and the screen if it is closed. -1: stay on the one that is on, go on in turn. false: the screen loop is busy.
bool showGuardScene(int i, bool repeat);

// Log of the Measure screen: a ring in PSRAM. Frame n has been written when shownNext > n.
struct ShownFrame {
  int64_t us;       // time it was shown: Unix microseconds (UTC) by the board clock
  uint32_t drawUs;  // how long the redraw of the frame took
  uint8_t synced;   // the clock had been synced over NTP by that moment
};
static const uint32_t SHOWN_CAP = 131072;             // 2 MB, about 1.8 h at 20 frames/s
static const uint32_t SHOWN_KEEP = SHOWN_CAP - 1024;  // a margin, so that frames are not overwritten while being sent
extern ShownFrame* shown;
extern std::atomic<uint32_t> shownNext;
extern std::atomic<uint32_t> measureSession;  // a new one every time the screen is opened: frame numbers start from zero

void otaBegin();                           // free the display and draw the progress bar
void otaProgress(int percent);
void otaEnd(const char* error = nullptr);  // nullptr: success

// ---------------- COCO pictures COCO: images.cpp ----------------

static const int IMAGE_NAME_SIZE = 32;
void imagesBegin();
int imageCount();                // places in the list; a deleted picture has an empty name
const char* imageName(int i);
uint32_t imageBytes(int i);
int findImage(const char* name);  // -1: none
uint32_t imagesTotal();
uint32_t imagesFree();
bool imageSize(const uint8_t* jpg, size_t size, int& w, int& h);  // false: not a JPEG, or one the board cannot read
uint8_t* loadImage(int i, size_t& size);                          // nullptr: failed; return the memory with free()
bool saveImage(const char* name, const uint8_t* data, size_t size);
bool removeImage(int i);

// A picture sent to be shown: it is in PSRAM and is not written to flash. Only the last one is kept.
void keepSent(const char* name, uint8_t* jpg, size_t size);  // takes over the memory of jpg
uint8_t* loadSent(size_t& size);                             // a copy, as with loadImage()
const char* sentName();
uint32_t sentId();  // its number counting from startup, 0: nothing sent yet

// The scenes of the Guard screen, all in one file (scene.h), also in flash: `make guard` uploads it.
int guardScenes();                                          // 0: none have been uploaded
uint32_t guardPack();                                       // grows with every upload
bool guardName(int i, char* name, size_t size);             // false: no such scene
uint8_t* guardFile(int i, bool figure, size_t& size);       // a copy, as with loadImage()
const char* saveGuard(uint8_t* data, size_t size);          // takes over the memory; nullptr: saved, otherwise what is wrong

// ---------------- board: board.cpp ----------------

extern const char FIRMWARE_VERSION[];  // "1.0.0"
extern const char FIRMWARE_BUILT[];    // "26.12.2026 10:12", the time of the computer it was built on
void boardBegin();
int cpuLoad(int core);      // percent over the last second
float chipTemp();           // °C of the die; NAN: the sensor did not answer
const char* resetReason();  // what made the board start
uint32_t appSize();         // bytes in flash

// The pin that plays the motion sensor of the camera.
struct Signal {
  bool on;
  int64_t raisedUs, loweredUs;  // by the board clock, 0: not yet
};
void signalFor(uint32_t ms);  // raise it for so long; if it is up already, the time starts anew. 0: lower it
Signal signalNow();

// ---------------- network and clock: net.cpp ----------------

void netBegin();
void netLoop();  // call it from the main loop: receiving firmware happens inside
String netStatus();
String netDetails();
String clockDetails();
long clockAge();  // seconds since the clock was checked over NTP, -1: not yet
int64_t clockUs();
bool clockSynced();
