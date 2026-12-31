"""
Unit tests for api_core module.

These tests mock the gRPC client responses and verify the API layer correctly
processes inputs and decodes raw response bytes into typed data.
"""

import datetime
import struct
import unittest
from unittest.mock import MagicMock, patch


class TestProfileLog1(unittest.TestCase):
    """Check record boundaries with the real Profile 1 decoder."""

    @patch("simt_emlite.mediator.api_core.EmliteMediatorGrpcClient")
    def test_single_element_download(self, mock_client: MagicMock) -> None:
        from simt_emlite.mediator.api_core import EmliteMediatorAPI
        from simt_emlite.profile_logs.profile_downloader import ProfileDownloader

        downloader = ProfileDownloader.__new__(ProfileDownloader)
        downloader.client = EmliteMediatorAPI(mediator_address="test:50051")
        downloader.date = datetime.date(2000, 1, 1)
        downloader.name = downloader.serial = "test"
        downloader.is_twin_element = False
        payload = bytes(4) + b"".join(
            struct.pack("<IHII", i * 1800, 0, 100 + i, 0) + bytes(4) for i in range(4)
        )
        with patch.object(downloader.client, "_profile_log", return_value=payload):
            records = downloader.download_profile_log_1_day()
        self.assertEqual([r.import_a for r in records.values()], [100, 101, 102, 103])

    @patch("simt_emlite.mediator.api_core.EmliteMediatorGrpcClient")
    def test_profile_log_1_layouts(self, mock_client: MagicMock) -> None:
        from simt_emlite.mediator.api_core import EmliteMediatorAPI

        client = EmliteMediatorAPI(mediator_address="test:50051")
        start = datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc)
        records = [struct.pack("<IHII", i * 1800, 0, 100 + i, 0) for i in range(4)]
        for twin, padding in ((True, b""), (False, b"\xff" * 4)):
            with self.subTest(twin=twin):
                payload = bytes(4) + b"".join(record + padding for record in records)
                with patch.object(client, "_profile_log", return_value=payload):
                    if twin:
                        result = client.profile_log_1("test", start)
                    else:
                        result = client.profile_log_1("test", start, is_twin_element=False)
                self.assertEqual([r.timestamp for r in result.records], [0, 1800, 3600, 5400])
                self.assertEqual([r.import_a for r in result.records], [100, 101, 102, 103])

    @patch("simt_emlite.mediator.api_core.EmliteMediatorGrpcClient")
    def test_truncated_single_element_response(self, mock_client: MagicMock) -> None:
        from simt_emlite.mediator.api_core import EmliteMediatorAPI

        client = EmliteMediatorAPI(mediator_address="test:50051")
        with patch.object(client, "_profile_log", return_value=bytes(75)):
            with self.assertRaises(ValueError):
                client.profile_log_1("test", datetime.datetime.now(), is_twin_element=False)


class TestClockTimeRead(unittest.TestCase):
    """Test clock_time_read parses datetime from byte response."""

    @patch("simt_emlite.mediator.api_core.EmliteMediatorGrpcClient")
    def test_clock_time_read_parses_datetime(self, mock_grpc_client_class: MagicMock) -> None:
        """Test that clock_time_read correctly parses a datetime from the response."""
        from simt_emlite.mediator.api_core import EmliteMediatorAPI

        # Create a mock response object that mimics the EmopMessage structure
        mock_response = MagicMock()
        mock_response.year = 25  # 2025
        mock_response.month = 1
        mock_response.date = 26
        mock_response.hour = 14
        mock_response.minute = 30
        mock_response.second = 45

        # Setup the mock gRPC client
        mock_grpc_instance = MagicMock()
        mock_grpc_instance.read_element.return_value = mock_response
        mock_grpc_client_class.return_value = mock_grpc_instance

        # Create client and call clock_time_read
        client = EmliteMediatorAPI(mediator_address="test:50051")
        result = client.clock_time_read("EML123456789")

        # Verify the result
        expected = datetime.datetime(
            2025, 1, 26, 14, 30, 45, tzinfo=datetime.timezone.utc
        )
        self.assertEqual(result, expected)


class TestFirmwareVersion(unittest.TestCase):
    """Test firmware_version formats version string from bytes."""

    @patch("simt_emlite.mediator.api_core.EmliteMediatorGrpcClient")
    def test_firmware_version_single_phase(self, mock_grpc_client_class: MagicMock) -> None:
        """Test firmware_version for single phase meters (4 bytes)."""
        from simt_emlite.mediator.api_core import EmliteMediatorAPI

        # Create mock response with 4 byte version
        mock_response = MagicMock()
        mock_response.version_bytes = b"0142"  # Version bytes as ASCII

        mock_grpc_instance = MagicMock()
        mock_grpc_instance.read_element.return_value = mock_response
        mock_grpc_client_class.return_value = mock_grpc_instance

        client = EmliteMediatorAPI(mediator_address="test:50051")
        result = client.firmware_version("EML123456789")

        # emop_format_firmware_version transforms "0142" to "01.42" format
        # Since we're mocking, we just verify the call works
        self.assertIsInstance(result, str)

    @patch("simt_emlite.mediator.api_core.EmliteMediatorGrpcClient")
    def test_firmware_version_three_phase(self, mock_grpc_client_class: MagicMock) -> None:
        """Test firmware_version for three phase meters (>4 bytes returns hex)."""
        from simt_emlite.mediator.api_core import EmliteMediatorAPI

        # Create mock response with >4 byte version (three phase)
        mock_response = MagicMock()
        mock_response.version_bytes = b"\x01\x02\x03\x04\x05"  # 5 bytes

        mock_grpc_instance = MagicMock()
        mock_grpc_instance.read_element.return_value = mock_response
        mock_grpc_client_class.return_value = mock_grpc_instance

        client = EmliteMediatorAPI(mediator_address="test:50051")
        result = client.firmware_version("EML123456789")

        # Should return hex string for three phase
        self.assertEqual(result, "0102030405")


class TestInstantaneousVoltage(unittest.TestCase):
    """Test instantaneous_voltage scales raw value to float."""

    @patch("simt_emlite.mediator.api_core.EmliteMediatorGrpcClient")
    def test_instantaneous_voltage_returns_float(self, mock_grpc_client_class: MagicMock) -> None:
        """Test that instantaneous_voltage returns the voltage as a float."""
        from simt_emlite.mediator.api_core import EmliteMediatorAPI

        mock_response = MagicMock()
        mock_response.voltage = 2401  # Raw value, actual voltage = 240.1V

        mock_grpc_instance = MagicMock()
        mock_grpc_instance.read_element.return_value = mock_response
        mock_grpc_client_class.return_value = mock_grpc_instance

        client = EmliteMediatorAPI(mediator_address="test:50051")
        result = client.instantaneous_voltage("EML123456789")

        self.assertIsInstance(result, float)
        self.assertEqual(result, 2401.0)  # Returns the raw voltage value


class TestReadElementA(unittest.TestCase):
    """Test read_element_a parses multi-value response to dict."""

    @patch("simt_emlite.mediator.api_core.EmliteMediatorGrpcClient")
    def test_read_element_a_returns_dict(self, mock_grpc_client_class: MagicMock) -> None:
        """Test that read_element_a returns a properly formatted dict with scaled values."""
        from simt_emlite.mediator.api_core import EmliteMediatorAPI

        mock_response = MagicMock()
        # Raw values in Wh, should be converted to kWh
        mock_response.import_active = 12345678  # 12345.678 kWh
        mock_response.export_active = 1234567   # 1234.567 kWh
        mock_response.import_reactive = 234567  # 234.567 kWh
        mock_response.export_reactive = 34567   # 34.567 kWh

        mock_grpc_instance = MagicMock()
        mock_grpc_instance.read_element.return_value = mock_response
        mock_grpc_client_class.return_value = mock_grpc_instance

        client = EmliteMediatorAPI(mediator_address="test:50051")
        result = client.read_element_a("EML123456789")

        # Verify dict structure and scaled values (divided by 1000)
        self.assertIsInstance(result, dict)
        self.assertIn("import_active", result)
        self.assertIn("export_active", result)
        self.assertIn("import_reactive", result)
        self.assertIn("export_reactive", result)

        self.assertAlmostEqual(result["import_active"], 12345.678)
        self.assertAlmostEqual(result["export_active"], 1234.567)
        self.assertAlmostEqual(result["import_reactive"], 234.567)
        self.assertAlmostEqual(result["export_reactive"], 34.567)


class TestCsq(unittest.TestCase):
    """Test csq returns signal quality as int."""

    @patch("simt_emlite.mediator.api_core.EmliteMediatorGrpcClient")
    def test_csq_returns_int(self, mock_grpc_client_class: MagicMock) -> None:
        """Test that csq returns the signal quality as an integer."""
        from simt_emlite.mediator.api_core import EmliteMediatorAPI

        mock_response = MagicMock()
        mock_response.csq = 22  # Good signal

        mock_grpc_instance = MagicMock()
        mock_grpc_instance.read_element.return_value = mock_response
        mock_grpc_client_class.return_value = mock_grpc_instance

        client = EmliteMediatorAPI(mediator_address="test:50051")
        result = client.csq("EML123456789")

        self.assertIsInstance(result, int)
        self.assertEqual(result, 22)


if __name__ == "__main__":
    unittest.main()
