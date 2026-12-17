import json
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pymupdf
from docx import Document
import prepare
import reverse
import converter

class ReverseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 한국어 전용 문서 기준 검사. 한영 혼합 기본값(kor+eng)은 OcrQualityTests에서 검사.
        cls.env=patch.dict('os.environ',{'PDF_OCR_LANGUAGE':'kor'});cls.env.start()
        cls.temp=tempfile.TemporaryDirectory()
        cls.root=Path(cls.temp.name)
        cls.native=cls.root/'일반.pdf';cls.scan=cls.root/'스캔.pdf'
        with pymupdf.open() as doc:
            p=doc.new_page()
            p.insert_text((50,60),'한글 문서 변환 테스트',fontname='korea',fontsize=18)
            p.insert_text((50,100),'한국어 문장을 수정할 수 있습니다.',fontname='korea',fontsize=12)
            for y in (150,190,230):p.draw_line((50,y),(350,y))
            for x in (50,200,350):p.draw_line((x,150),(x,230))
            for x,y,t in [(65,175,'항목'),(215,175,'금액'),(65,215,'교재'),(215,215,'10000')]:p.insert_text((x,y),t,fontname='korea',fontsize=12)
            doc.save(cls.native)
            with pymupdf.open() as raster:
                q=raster.new_page();q.insert_image(q.rect,pixmap=p.get_pixmap(dpi=300));raster.save(cls.scan)
        cls.docx,cls.report=prepare.prepare(cls.native,cls.root/'native-out',log=lambda _:None)
        cls.ocr_docx,cls.ocr_report=prepare.prepare(cls.scan,cls.root/'ocr-out',log=lambda _:None)
    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup();cls.env.stop()

    def test_native_korean_and_table(self):
        self.assertFalse(self.report['pages'][0]['ocr'])
        self.assertIn('한국어 문장을 수정할 수 있습니다.',prepare.docx_text(self.docx))
        tables=Document(self.docx).tables
        self.assertEqual(len(tables),1)
        self.assertEqual(tables[0].cell(1,0).text,'교재')
        self.assertEqual(self.report['docx_text_retention'],1.0)

    def test_real_korean_ocr_and_grid(self):
        self.assertTrue(self.ocr_report['pages'][0]['ocr'])
        text=prepare.normalized(prepare.docx_text(self.ocr_docx))
        self.assertIn('한글문서변환테스트',text)
        self.assertIn('한국어문장을수정할수있습니다',text)
        self.assertIn('교재',text)
        self.assertIn('10000',text)
        self.assertTrue(Document(self.ocr_docx).tables)
        self.assertTrue(self.ocr_report['warnings'])

    def test_mixed_pdf(self):
        mixed=self.root/'mixed.pdf'
        with pymupdf.open() as d:
            for file in (self.native,self.scan):
                with pymupdf.open(file) as source:d.insert_pdf(source)
            d.save(mixed)
        docx,report=prepare.prepare(mixed,self.root/'mixed-out',log=lambda _:None)
        self.assertEqual([p['ocr'] for p in report['pages']],[False,True])
        self.assertEqual(prepare.normalized(prepare.docx_text(docx)).count('한글문서변환테스트'),2)

    def test_bad_and_encrypted(self):
        bad=self.root/'bad.pdf';bad.write_bytes(b'bad')
        with self.assertRaises(Exception):prepare.prepare(bad,self.root/'bad-out')
        encrypted=self.root/'locked.pdf'
        with pymupdf.open() as d:d.new_page();d.save(encrypted,encryption=pymupdf.PDF_ENCRYPT_AES_256,user_pw='pw',owner_pw='owner')
        with self.assertRaises(ValueError):prepare.prepare(encrypted,self.root/'locked-out')

    def test_model_integrity(self):
        folder=prepare.verify_models()
        self.assertTrue((folder/'kor.traineddata').exists())

    def fake_prepare(self,src,folder,mode,log):
        shutil.copy2(self.docx,folder/'편집용.docx')
        (folder/'추출문자.txt').write_text('한글')
        return folder/'편집용.docx',json.loads(json.dumps(self.report))

    def test_completion_skip_and_deleted_hwp_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);watch=root/'input';watch.mkdir();src=watch/'보고서.pdf';shutil.copy2(self.native,src)
            engine=MagicMock()
            def save(a,b):
                Path(b).write_bytes(bytes.fromhex('d0cf11e0a1b11ae1')+b'test only')
                return {'hancom_version':'MOCK','hwp_text_retention':1.0}
            engine.convert.side_effect=save
            with patch.object(reverse,'prepare',side_effect=self.fake_prepare):
                self.assertTrue(reverse.process(src,watch,root/'output',engine))
                self.assertFalse(reverse.process(src,watch,root/'output',engine))
                manifest=root/'output'/src.name/'.complete.json'
                old=json.loads(manifest.read_text(encoding='utf-8'));old['version']=1
                manifest.write_text(json.dumps(old),encoding='utf-8')
                self.assertTrue(reverse.process(src,watch,root/'output',engine))
                (root/'output'/(src.name+' (1)')/'보고서.hwp').unlink()
                self.assertTrue(reverse.process(src,watch,root/'output',engine))
            self.assertTrue(src.exists())

    def test_flat_folder_and_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);watch=root/'input';watch.mkdir();src=watch/'보고서.pdf';shutil.copy2(self.native,src)
            engine=MagicMock();calls=[0]
            def save(a,b):
                calls[0]+=1
                Path(b).write_bytes(bytes.fromhex('d0cf11e0a1b11ae1')+b'v%d'%calls[0])
                return {'hancom_version':'MOCK','hwp_text_retention':1.0}
            engine.convert.side_effect=save
            flat=root/reverse.FLAT_FOLDER/'보고서.hwp'
            with patch.object(reverse,'prepare',side_effect=self.fake_prepare):
                self.assertTrue(reverse.process(src,watch,root/'output',engine))
                self.assertTrue(flat.read_bytes().endswith(b'v1'))
                self.assertFalse(reverse.process(src,watch,root/'output',engine))
                with src.open('ab') as f:f.write(b'\n% changed')
                self.assertTrue(reverse.process(src,watch,root/'output',engine))
            self.assertEqual([p.name for p in flat.parent.iterdir()],['보고서.hwp'])
            self.assertTrue(flat.read_bytes().endswith(b'v2'))
            events=[json.loads(l) for l in (root/'.events.jsonl').read_text(encoding='utf-8').splitlines()]
            self.assertEqual([e['event'] for e in events],['start','done','skip','start','done'])
            self.assertEqual(events[1]['flat'],str(flat))

    def test_failed_hwp_keeps_docx_not_completed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);watch=root/'in';watch.mkdir();src=watch/'보고서.pdf';shutil.copy2(self.native,src)
            engine=MagicMock();engine.convert.side_effect=RuntimeError('HWP failure')
            with patch.object(reverse,'prepare',side_effect=self.fake_prepare):
                with self.assertRaises(RuntimeError):reverse.process(src,watch,root/'out',engine)
            self.assertTrue((root/'확인 필요'/src.name/'편집용.docx').exists())
            self.assertFalse(list((root/'out').rglob('.complete.json')))

    def test_hwp_2018_2022_common_com_contract_mock(self):
        for version in ('10.0 (2018 mock)','12.0 (2022 mock)'):
            with self.subTest(version=version),tempfile.TemporaryDirectory() as tmp:
                dst=Path(tmp)/'result.hwp';app=MagicMock();pc=MagicMock();reg=MagicMock()
                app.Version=version;app.Open.return_value=True;app.RegisterModule.return_value=True
                app.GetTextFile.return_value=prepare.docx_text(self.docx)
                def save(*a):dst.write_bytes(bytes.fromhex('d0cf11e0a1b11ae1')+b'mock');return True
                app.SaveAs.side_effect=save
                client=types.ModuleType('win32com.client');client.DispatchEx=MagicMock(return_value=app)
                package=types.ModuleType('win32com');package.client=client
                with patch.dict(sys.modules,{'win32com':package,'win32com.client':client,'pythoncom':pc,'winreg':reg}):
                    result=converter.save_hwp(self.docx,dst)
                self.assertEqual(result['hwp_text_retention'],1.0)
                app.SaveAs.assert_called_once_with(str(dst),'HWP','')
                self.assertEqual(app.Open.call_count,2)
                self.assertFalse(app.XHwpWindows.Item(0).Visible)
                app.Quit.assert_called_once()



class OcrQualityTests(unittest.TestCase):
    def test_fragment_words_dropped(self):
        words=[('한글',(53,46,82,62),18),('츠',(51,46,62,53),18),('{그',(69,46,84,53),18),('문서',(105,46,136,62),18)]
        self.assertEqual([w for w,_,_ in prepare.rows(prepare.drop_fragments(words))[0]],['한글','문서'])

    def test_table_wall_splits_segment(self):
        words=[('항목',(66,166,88,176),12),('금액',(96,166,118,176),12)]
        self.assertEqual(len(prepare.segments(words)),1)
        self.assertEqual(len(prepare.segments(words,walls=[(92,150,190)])),2)

    def test_broken_pdf_leaves_no_work_folder(self):
        # 깨진 PDF에서 MuPDF가 파일을 쥔 채 실패하면 Windows에서 '.작업-' 폴더가 남고
        # 'WinError 32'가 원래 오류를 가렸다.
        with tempfile.TemporaryDirectory() as temp:
            temp=Path(temp);watch=temp/'in';out=temp/'out';watch.mkdir();out.mkdir()
            src=watch/'깨짐.pdf';src.write_bytes(b'%PDF-1.4 broken')
            with self.assertRaises(ValueError):
                reverse.process(src,watch,out,engine=None)
            self.assertFalse(list(out.rglob('.작업-*')))

    def test_non_ascii_tessdata_path(self):
        # Tesseract는 '한글로 바꾸기' 같은 비ASCII 경로의 학습 데이터를 열지 못한다.
        folder=prepare.verify_models()
        str(folder).encode('ascii')
        self.assertTrue((folder/'kor.traineddata').is_file())

    def test_spacing_restored_from_gaps(self):
        def ch(c,x0,x1):return {'c':c,'bbox':(x0,0,x1,10)}
        raw={'blocks':[{'lines':[{'spans':[{'size':12,'chars':[
            ch('본',0,9),ch('문',16,23),ch('서',23,32),ch('는',32,41),ch('A',48,54),ch('I',54,57)]}]}]}]}
        self.assertEqual([w for w,_,_ in prepare.spaced_lines(raw)[0]],['본','문서는','AI'])

    def test_mixed_korean_english_scan(self):
        with tempfile.TemporaryDirectory() as temp, pymupdf.open() as doc:
            temp=Path(temp);p=doc.new_page()
            p.insert_text((50,80),'한국관광공사 TourAPI 장소 정보를 사용합니다.',fontname='korea',fontsize=12)
            p.insert_text((50,110),'테이블 app_user 컬럼 user_id 설명',fontname='korea',fontsize=12)
            with pymupdf.open() as raster:
                q=raster.new_page();q.insert_image(q.rect,pixmap=p.get_pixmap(dpi=200));raster.save(temp/'scan.pdf')
            with patch.dict('os.environ',{},clear=False) as env:
                env.pop('PDF_OCR_LANGUAGE',None)
                docx,report=prepare.prepare(temp/'scan.pdf',temp/'out',log=lambda _:None)
            self.assertEqual(report['ocr_language'],'kor+eng')
            text=prepare.docx_text(docx)
            self.assertIn('TourAPI',prepare.normalized(text))  # 한국어 전용(kor)이면 '100|' 등으로 깨짐
            self.assertIn('테이블 app_user',text)  # 띄어쓰기 유지, 탭으로 쪼개지지 않음


class DocxImportRegressionTests(unittest.TestCase):
    def test_requires_insert_option_to_avoid_hanword(self):
        app=MagicMock()
        app.Open.side_effect=lambda path,fmt,args: 'insert:true' in args
        method=converter.open_docx_in_hwp(app,Path('input.docx'))
        self.assertEqual(method,'OOXML 삽입')
        app.Open.assert_called_once_with('input.docx','OOXML','forceopen:true;insert:true')
        app.Clear.assert_called_once_with(1)

    def test_fallback_keeps_insert_and_clears_partial_document(self):
        app=MagicMock();app.Open.side_effect=[False,True]
        method=converter.open_docx_in_hwp(app,Path('input.docx'))
        self.assertEqual(method,'자동 인식 삽입')
        self.assertEqual(app.Clear.call_count,2)
        self.assertEqual(app.Open.call_args_list[1].args,('input.docx','','forceopen:true;insert:true'))

    def test_both_failed_raise_no_false_success(self):
        app=MagicMock();app.Open.return_value=False
        with self.assertRaisesRegex(RuntimeError,'Open 반환값 False'):
            converter.open_docx_in_hwp(app,Path('input.docx'))
        app.SaveAs.assert_not_called()

if __name__=='__main__':unittest.main()
