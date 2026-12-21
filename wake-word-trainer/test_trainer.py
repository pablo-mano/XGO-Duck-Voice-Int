import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import numpy as np

import app
import trainer as t


class TrainerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        override = patch.object(t, 'WORK', Path(tmp.name))
        override.start()
        self.addCleanup(override.stop)
        self.text = "Hej Kropka"
        self.project = t.project(self.text)

    def test_local_audio(self):
        data = dict(phrase=self.text, kind="yes")
        pcm = (np.sin(np.arange(t.RATE)*.1)*8000).astype("<i2").tobytes()
        with self.assertRaises(ValueError):
            app.process("record",data,bytes(len(pcm)))
        files = app.process("record",data,pcm)["files"]
        self.assertEqual(len(files["yes"]), 1)
        with self.assertRaises(ValueError):
            app.process("record",dict(data,kind="no"),pcm)
        self.assertEqual(app.process("state",{"phrase":"Co słychać"},None)["files"]["yes"], [])
        with self.assertRaises(ValueError):
            app.process("play",dict(data,file="../app.py"),None)
        data["file"] = files["yes"][0]
        self.assertEqual(t.decode(app.process("play",data,None)[0]).shape,(16000,))
        app.process("remove",data,None)
        self.assertFalse(list(self.project.glob("*.wav")))

    def test_phrase_boundaries(self):
        for text in [" ","-r 1","A/B","Hej kropka!","-r","za "*19]:
            with self.assertRaises(ValueError):
                t.phrase(text)
        self.assertEqual(t.project("hej   kropka"), self.project)
        self.assertNotIn("hej kropka", t.confusers(self.text))

    def test_split_before_augmentation(self):
        train, check = t.partition(list(range(17)), np.random.default_rng(1))
        self.assertTrue(check)
        self.assertFalse(set(train).intersection(check))
        self.assertEqual(len(train)+len(check),17)

    def test_train_without_speech_engine_and_load_in_xgo(self):
        with self.assertRaises(ValueError):
            t.train(self.text,self.project,False,24,lambda *_:None)
        for i in range(8):
            x = (np.sin(np.arange(11600)*(.04+i*.03))*9000).astype("<i2")
            app.process("record", dict(phrase=self.text,kind="yes" if i<4 else "no"),x.tobytes())
        model, profile = t.train(self.text,self.project,False,24,lambda *_:None)
        self.assertEqual(len(profile["validation"]),2)
        self.assertTrue(all(c["source"]=="mic" for c in profile["validation"]))
        with zipfile.ZipFile(io.BytesIO(t.package(model, profile, .77))) as z:
            self.assertEqual(set(z.namelist()),{"profile.json","wake.onnx"})
            self.assertEqual(json.loads(z.read("profile.json"))["threshold"],.77)
            path = self.project/"wake.onnx"
            path.write_bytes(z.read("wake.onnx"))
        mgr = t.WakeWordManager(model_path=str(path),input_scale=1.,backend="onnx")
        self.assertTrue(mgr._load_model())
        audio = np.random.default_rng(5).normal(0,.1,t.WINDOW).astype("f")
        expected = t.session(model).run(None,{"features":t.features(audio)[None]})[0][0,0]
        self.assertAlmostEqual(mgr._predict(audio),float(expected),places=5)
        with self.assertRaises(ValueError):
            t.package(b"wrong",profile,.77)
