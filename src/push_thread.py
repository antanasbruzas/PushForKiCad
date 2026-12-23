import os
import webbrowser
import shutil
import json
import requests
import re
import wx
import time
import tempfile
from threading import Event, Thread
from .result_event import *
from .config import *
from .auth import AislerAuth, AuthError

UNEXPECTED_ERROR = 'We encountered an unexpected error. Please push again and contact the support if the error persists.'


class PushCancelled(Exception):
    pass


class PushThread(Thread):
    def __init__(self, wxObject):
        Thread.__init__(self)
        self.wxObject = wxObject
        self.cancelled = Event()
        self.start()

    def cancel(self):
        self.cancelled.set()

    def wait(self, seconds):
        if self.cancelled.wait(seconds):
            raise PushCancelled()

    def run(self):
        temp_dir = tempfile.mkdtemp()
        fd, temp_file = tempfile.mkstemp()
        # close temporary created file to be able to delete it later
        os.close(fd)

        try:
            self.push(temp_dir, temp_file)
        except PushCancelled:
            # The user closed the status window
            pass
        finally:
            # delete temporary data
            for path in (temp_file, temp_file + '.zip'):
                if os.path.exists(path):
                    os.remove(path)
            shutil.rmtree(temp_dir, ignore_errors = True)

    def push(self, temp_dir, temp_file):
        board = pcbnew.GetBoard()
        title_block = board.GetTitleBlock()
        self.report(10)
        match = re.match(
            '^AISLER Project ID: ([A-Z]{8})$',
            title_block.GetComment(commentLineIdx))
        if match:
            project_id = match.group(1)
        else:
            project_id = False

        # Override a few design parameters as our CAM takes care of this
        settings = board.GetDesignSettings()
        settings.m_SolderMaskMargin = 0
        settings.m_SolderMaskMinWidth = 0

        pctl = pcbnew.PLOT_CONTROLLER(board)

        popt = pctl.GetPlotOptions()
        popt.SetOutputDirectory(temp_dir)
        popt.SetPlotFrameRef(False)
        popt.SetSketchPadLineWidth(pcbnew.FromMM(0.1))
        popt.SetAutoScale(False)
        popt.SetScale(1)
        popt.SetMirror(False)
        popt.SetUseGerberAttributes(True)

        popt.SetUseGerberProtelExtensions(False)
        popt.SetUseAuxOrigin(False)
        popt.SetSubtractMaskFromSilk(False)
        popt.SetDrillMarksType(pcbnew.DRILL_MARKS_NO_DRILL_SHAPE)

        self.report(15)
        for layer_info in plotPlan:
            if board.IsLayerEnabled(layer_info[1]):
                pctl.SetLayer(layer_info[1])
                pctl.OpenPlotfile(
                    layer_info[0],
                    pcbnew.PLOT_FORMAT_GERBER,
                    layer_info[2])
                pctl.PlotLayer()

        pctl.ClosePlot()

        # Write excellon drill files
        self.report(20)
        drlwriter = pcbnew.EXCELLON_WRITER(board)

        # mirrot, header, offset, mergeNPTH
        drlwriter.SetOptions(
            False,
            True,
            pcbnew.VECTOR2I(0, 0),
            False)
        drlwriter.SetFormat(False)
        drlwriter.CreateDrillandMapFilesSet(pctl.GetPlotDirName(), True, False)

        # # Write netlist to enable Smart Tests
        self.report(25)
        netlist_writer = pcbnew.IPC356D_WRITER(board)
        netlist_writer.Write(os.path.join(temp_dir, netlistFilename))

        # # Export component list
        self.report(30)
        components = []
        footprints = list(board.GetFootprints())
        for i, f in enumerate(footprints):
            footprint_name = str(f.GetFPID().GetLibItemName())

            layer = {
                pcbnew.F_Cu: 'top',
                pcbnew.B_Cu: 'bottom',
            }.get(f.GetLayer())

            attrs = f.GetAttributes()
            parsed_attrs = self.parse_attrs(attrs)

            # Ignore logos and mounting holes
            if parsed_attrs['not_in_bom']:
                continue

            mount_type = 'smt' if parsed_attrs['smd'] else 'tht'  # If not smd nor tht it iss 'other'. Consider other as tht.
            placed = not parsed_attrs['do_not_place']

            components.append({
                'pos_x': f.GetPosition()[0] / 1000000.0,
                'pos_y': f.GetPosition()[1] * -1.0 / 1000000.0,
                'rotation': f.GetOrientation().AsDegrees(),
                'side': layer,
                'designator': f.GetReference(),
                'mpn': self.getMpnFromFootprint(f),
                'pack': footprint_name,
                'value': f.GetValue(),
                'mount_type': mount_type,
                'place': placed
            })

        with open((os.path.join(temp_dir, componentsFilename)), 'w') as outfile:
            json.dump(components, outfile)

        self.report(40)
        self.exportODB(board, os.path.join(temp_dir, odbFilename), 'zip')

        open(magicFilename, 'a').close()

        # # Create ZIP file
        self.report(50)
        zip_file = shutil.make_archive(temp_file, 'zip', temp_dir)
        props = board.GetProperties()
        if props.has_key('aisler_local_export_path'):
            if props['aisler_local_export_path'] != '':
                path = os.path.dirname(os.path.abspath(board.GetFileName())) + '/' + props['aisler_local_export_path']
                path = os.path.normpath(path)
                if not os.path.isdir(path):
                    os.makedirs(path)
            else:
                path = os.path.dirname(os.path.abspath(board.GetFileName()))
            filename = "aisler_export_" + os.path.splitext(os.path.basename(board.GetFileName()))[0] + '.zip'
            shutil.copy(zip_file, os.path.join(path, filename))
            self.report(-1)
        elif props.has_key('aisler_export_locally'):
            path = os.path.dirname(os.path.abspath(board.GetFileName()))
            filename = "aisler_export_" + os.path.splitext(os.path.basename(board.GetFileName()))[0] + '.zip'
            shutil.copy(zip_file, os.path.join(path, filename))
            self.report(-1)
        else:
            self.push_to_webservice(zip_file, project_id, board)

    def push_to_webservice(self, zip_file, project_id, board):
        try:
            self.upload(zip_file, project_id, board)
        except PushCancelled:
            raise
        except AuthError as e:
            self.report(-1, str(e))
        except requests.exceptions.RequestException:
            self.report(-1, 'Could not connect to AISLER. Please check your internet connection and push again.')
        except Exception as e:
            # Never leave the dialog waiting forever, and say what happened for the support
            self.report(-1, '%s (%s: %s)' % (UNEXPECTED_ERROR, type(e).__name__, e))

    def failure(self, step, rsp):
        # Names the step and AISLER's request ID, so the support can find the request
        details = '%s: HTTP %d' % (step, rsp.status_code)
        request_id = rsp.headers.get('X-Request-Id')
        if request_id:
            details += ', request ' + request_id
        return '%s (%s)' % (UNEXPECTED_ERROR, details)

    def upload(self, zip_file, project_id, board):
        title_block = board.GetTitleBlock()

        self.report(60, 'Uploading...')
        if project_id:
            # Adding revisions to existing projects requires the user to be signed in
            auth = AislerAuth(self.report, self.wait)
            upload_url = self.project_upload_url(project_id, auth)
            if not upload_url:
                return
        else:
            rsp = requests.get(baseUrl + '/p/new.json?ref=KiCadPush')
            data = json.loads(rsp.content)
            upload_url = data['upload_url']
            if not title_block.GetComment(commentLineIdx):
                title_block.SetComment(commentLineIdx, 'AISLER Project ID: ' + data['project_id'])

        title = title_block.GetTitle()
        if title == '':
            title = os.path.splitext(os.path.basename(board.GetFileName()))[0]

        # The upload URL is signed by AISLER, so the upload itself needs no further authentication
        self.report(60, 'Uploading...')
        with open(zip_file, 'rb') as f:
            rsp = requests.post(
                upload_url,
                files={'upload[file]': f},
                data={'upload[title]': title})

        if not rsp.ok:
            self.report(-1, self.failure('upload', rsp))
            return

        urls = json.loads(rsp.content)

        progress = 0
        message = ''
        while progress < 100:
            time.sleep(pollingInterval)
            # Like the upload, the status needs no authentication
            poll = requests.get(urls['callback'])
            try:
                status = poll.json()
            except requests.exceptions.JSONDecodeError:
                status = None
            if not isinstance(status, dict) or 'progress' not in status:
                self.report(-1, self.failure('status', poll))
                return

            progress = status['progress']
            message = status['message']
            if progress == -1:
                break
            self.report(progress, message)

        self.report(progress, message)

        if progress != -1:
            webbrowser.open(urls['redirect'])

    def project_upload_url(self, project_id, auth):
        # AISLER hands out an upload URL for projects of the signed in user
        rsp = self.request_project(project_id, auth)
        if rsp.status_code in (403, 404):
            message = 'Your AISLER project %s could not be found in your AISLER account. If you deleted it or started over, remove the reference from the comment block in PCB Page Settings and push again. If it belongs to another AISLER account, delete %s in your KiCad settings directory to sign in with that account.' % (project_id, tokenStoreFilename)
            self.report(-1, message)
            return None

        try:
            upload_url = rsp.json().get('importUrl') if rsp.ok else None
        except ValueError:
            upload_url = None
        if not upload_url:
            self.report(-1, self.failure('project', rsp))
        return upload_url

    def request_project(self, project_id, auth):
        for _ in range(3):
            # May ask the user to sign in, so do this before reporting the upload
            access_token = auth.get_access_token()
            self.report(60, 'Uploading...')
            rsp = requests.get(
                baseUrl + '/p/' + project_id + '.json',
                headers={'Authorization': 'Bearer ' + access_token},
                allow_redirects=False,
                timeout=60)
            # AISLER redirects to its sign-in page if it does not accept the token
            if rsp.status_code != 401 and not rsp.is_redirect:
                return rsp
            # Token was revoked or expired early, refresh it or else sign in again
            auth.invalidate()
        raise AuthError('Signing in to AISLER failed. Please push again.')

    def report(self, progress, message=None, link=None):
        # The window no longer exists after the user closed it
        if self.cancelled.is_set():
            raise PushCancelled()
        wx.PostEvent(self.wxObject, ResultEvent(progress, message, link))

    def getMpnFromFootprint(self, f):
        keys = ['mpn', 'MPN', 'Mpn', 'AISLER_MPN']
        for key in keys:
            if f.HasField(key):
                return f.GetField(key).GetText()

    def exportODB(self, board, outputFilename, compression):
        odbTmpFolder = tempfile.mkdtemp()

        # Parameters defined by PCB_IO_ODBPP::SaveBoard in https://gitlab.com/kicad/code/kicad/-/blob/master/pcbnew/pcb_io/odbpp/pcb_io_odbpp.cpp
        properties = pcbnew.str_utf8_Map()
        properties['units'] = pcbnew.UTF8('mm')
        properties['sigfig'] = pcbnew.UTF8('6')
        pcbnew.PCB_IO_MGR.Save(pcbnew.PCB_IO_MGR.ODBPP, odbTmpFolder, board, properties)

        shutil.make_archive(outputFilename, compression, odbTmpFolder)
        shutil.rmtree(odbTmpFolder, ignore_errors = True)

    def parse_attr_flag(self, attr, mask):
        return mask == (attr & mask)

    def parse_attrs(self, attrs):
        return {} if not isinstance(attrs, int) else {
            'tht': self.parse_attr_flag(attrs, pcbnew.FP_THROUGH_HOLE),
            'smd': self.parse_attr_flag(attrs, pcbnew.FP_SMD),
            'not_in_pos': self.parse_attr_flag(attrs, pcbnew.FP_EXCLUDE_FROM_POS_FILES),
            'not_in_bom': self.parse_attr_flag(attrs, pcbnew.FP_EXCLUDE_FROM_BOM),
            'not_in_plan': self.parse_attr_flag(attrs, pcbnew.FP_BOARD_ONLY),
            'do_not_place': self.parse_attr_flag(attrs, pcbnew.FP_DNP)
        }
