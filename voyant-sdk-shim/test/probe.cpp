// Black-box probe of the wrapper libraries' observable behaviour (stdout text, return values) in
// the cases the headers leave open. Run linked against Voyant's libraries to learn the behaviour,
// and against ours to show it matches.   probe RECORDING.vynt OUT_DIR
#include <voyant_data_recorder.hpp>
#include <voyant_playback.hpp>

#include <iostream>

int main(int argc, char** argv)
{
    const std::string rec = argv[1], out = argv[2];
    for (double rate : {1.0, 2.5, 0.0005})
    {
        for (bool loop : {false, true})
        {
            std::cout << "--- rate " << rate << " loop " << loop << std::endl;
            VoyantPlayback pb(rate, loop);
            const bool ok = pb.openFile(rec);
            std::cout << "open=" << ok << std::endl;
        }
    }
    {
        std::cout << "--- open twice" << std::endl;
        VoyantPlayback pb(0.0);
        pb.openFile(rec);
        pb.openFile(rec);
        std::cout << "--- open missing after a good open" << std::endl;
        std::cout << "open=" << pb.openFile(out + "/missing.vynt") << " next=" << pb.nextFrame() << std::endl;
    }
    for (uint32_t perFile : {100u, 0u})
    {
        std::cout << "--- recorder framesPerFile " << perFile << std::endl;
        VoyantRecorderConfig cfg(out + "/probe" + std::to_string(perFile) + ".vynt");
        cfg.timestampFilename = false;
        cfg.overwrite         = true;
        cfg.framesPerFile     = perFile;
        VoyantRecorder r(cfg);
        VoyantPlayback pb(0.0);
        pb.openFile(rec);
        int n = 0;
        while (n < 250 && pb.nextFrame())
        {
            const RecordResult res = r.recordFrame(pb.currentFrame());
            if (res != RecordResult::Ok)
            {
                std::cout << "frame " << n << " result " << static_cast<int>(res) << std::endl;
            }
            ++n;
        }
        std::cout << "finalize=" << r.finalize() << std::endl;
        std::cout << "again=" << r.finalize() << " record-after=" << static_cast<int>(r.recordFrame(pb.currentFrame()))
                  << std::endl;
    }
    {
        std::cout << "--- recorder, no frames" << std::endl;
        VoyantRecorderConfig cfg(out + "/empty.vynt");
        cfg.timestampFilename = false;
        cfg.overwrite         = true;
        VoyantRecorder r(cfg);
        std::cout << "finalize=" << r.finalize() << std::endl;
    }
    {
        std::cout << "--- recorder, invalid" << std::endl;
        VoyantRecorderConfig cfg(out + "/x.txt");
        VoyantRecorder       r(cfg);
        std::cout << "finalize=" << r.finalize() << " record=" << static_cast<int>(r.recordFrame(VoyantFrame()))
                  << std::endl;
    }
    {
        std::cout << "--- recorder, destroyed without finalize" << std::endl;
        VoyantRecorderConfig cfg(out + "/dtor.vynt");
        cfg.timestampFilename = false;
        cfg.overwrite         = true;
        VoyantRecorder r(cfg);
        VoyantPlayback pb(0.0);
        pb.openFile(rec);
        pb.nextFrame();
        r.recordFrame(pb.currentFrame());
    }
    std::cout << "--- end" << std::endl;
    return 0;
}
