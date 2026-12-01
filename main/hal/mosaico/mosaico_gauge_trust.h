#pragma once

#include <cstdint>
#include <optional>

namespace mosaico_gauge_trust {
enum class Trust : uint8_t { Unknown, Untrusted, Trusted };

struct Sample {
    uint64_t ms;
    uint16_t designMah, remainingMah, rawCc, voltageMv;
    int16_t currentMa, averageMa;
    uint8_t soc;
    bool readable, eligible, counterValid, fullCharge;
};

// Presentation only: no estimate, persistent state, or power admission.
class Guard {
public:
    static constexpr uint64_t MaxGapMs = 90000; // includes the observed 60 s syslog cadence
    Trust trust() const { return state; }
    bool chargeSoon() const { return warning; }
    std::optional<uint8_t> percent() const
    {
        if (state == Trust::Trusted && previous.readable && previous.eligible &&
            previous.counterValid && !warning)
            return previous.soc;
        return std::nullopt;
    }

    void observe(const Sample& sample)
    {
        const bool consecutive = previous.readable && sample.readable &&
            sample.ms > previous.ms && sample.ms - previous.ms <= MaxGapMs;
        const bool gap = previous.readable && sample.ms > previous.ms &&
            sample.ms - previous.ms > MaxGapMs;
        const bool newProfile = sample.eligible && design && sample.designMah != design;
        if (sample.eligible) design = sample.designMah;
        if (gap || newProfile || (sample.readable && !sample.eligible))
            invalidate();

        const int stepCc = counterDelta(previous.rawCc, sample.rawCc);
        if (consecutive && previous.counterValid && sample.counterValid &&
            sample.fullCharge && sample.rawCc == 0 &&
            previous.rawCc != 0 && (stepCc < -1 || stepCc > 0))
            invalidate(); // full-charge zeroing, not discharge wrap

        const auto discharging = [](const Sample& s) {
            return s.eligible && s.counterValid &&
                s.currentMa < 0 && s.averageMa < 0 && !s.fullCharge;
        };
        if (!consecutive || newProfile || !discharging(previous) || !discharging(sample) ||
            previous.remainingMah == 0 || stepCc < 0) {
            restart(sample);
        } else {
            const int stepRm = int(previous.remainingMah) - sample.remainingMah;
            if (stepRm > stepCc + 2 || stepRm < -1) {
                // An EDV correction is not coulomb tracking and cannot
                // contribute recovery evidence, even if it ends the plateau.
                state = Trust::Untrusted;
                restart(sample);
            } else {
                ++intervals;
                cc += stepCc;
                if (stepCc > 0) ++ccSteps;
                if (stepRm > 0) ++rmSteps;
                const int rm = int(anchorRm) - sample.remainingMah;
                if (cc >= 5 && intervals >= 2) {
                    // Two native counts cover register quantization and
                    // non-atomic reads. A net plateau fails at +5 counts.
                    if (rm < cc - 2 || rm > cc + 2) {
                        state = Trust::Untrusted;
                        matchingWindows = 0;
                    } else if (ccSteps >= 2 && rmSteps >= 2) {
                        if (++matchingWindows == 2) {
                            state = Trust::Trusted;
                            matchingWindows = 0;
                        }
                    } else {
                        matchingWindows = 0;
                    }
                    anchor(sample);
                }
            }
        }

        // Display advisory only. In boot 474 the loaded 96% plateau crossed
        // 3.65 V before the EDV correction. This is not a shutdown threshold.
        const bool loaded = sample.readable && sample.currentMa <= -20 && sample.averageMa <= -20;
        const bool conflict = !sample.eligible || state != Trust::Trusted || sample.soc > 20;
        if (!consecutive || newProfile || !loaded || !conflict || sample.voltageMv > 3650) {
            lowSamples = 0;
            warning = false;
        }
        if (loaded && conflict && sample.voltageMv <= 3650) {
            if (!lowSamples) lowSince = sample.ms;
            if (lowSamples < 3) ++lowSamples;
            warning = lowSamples >= 3 && sample.ms - lowSince >= 10000;
        }
        previous = sample;
    }

    // Epoch changes revoke trust but never clear a recorded decoupling.
    void invalidate()
    {
        if (state == Trust::Trusted) state = Trust::Unknown;
        previous = {};
        matchingWindows = lowSamples = 0;
        warning = false;
    }

private:
    static int counterDelta(uint16_t before, uint16_t after)
    {
        const auto delta = static_cast<uint16_t>(after - before);
        return delta < 32768 ? int(delta) : int(delta) - 65536;
    }

    void anchor(const Sample& sample)
    {
        anchorRm = sample.remainingMah;
        cc = intervals = ccSteps = rmSteps = 0;
    }
    void restart(const Sample& sample)
    {
        anchor(sample);
        matchingWindows = 0;
    }

    Sample previous{};
    Trust state = Trust::Unknown;
    uint16_t design = 0, anchorRm = 0;
    int cc = 0;
    unsigned intervals = 0, ccSteps = 0, rmSteps = 0, matchingWindows = 0;
    uint64_t lowSince = 0;
    unsigned lowSamples = 0;
    bool warning = false;
};
} // namespace mosaico_gauge_trust
