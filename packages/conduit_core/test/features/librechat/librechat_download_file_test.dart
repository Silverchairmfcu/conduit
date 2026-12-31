import 'dart:typed_data';

import 'package:conduit_core/features/librechat/models/librechat_server.dart';
import 'package:conduit_core/features/librechat/services/librechat_api_service.dart';
import 'package:conduit_core/features/librechat/services/librechat_auth_service.dart';
import 'package:conduit_core/features/librechat/services/librechat_errors.dart';
import 'package:conduit_core/features/librechat/services/librechat_http_client.dart';
import 'package:conduit_core/features/librechat/services/librechat_session_handle.dart';
import 'package:conduit_core/features/librechat/services/librechat_session_store.dart';
import 'package:conduit_core/testing.dart';
import 'package:test/test.dart';

void main() {
  const server = LibreChatServer(baseUrl: 'https://chat.example.com');
  late FakeLibreChatServer fake;
  late LibreChatApiService api;

  setUp(() async {
    fake = FakeLibreChatServer()..addUser();
    final auth = LibreChatAuthService(server, adapter: fake);
    addTearDown(auth.close);
    final signedIn =
        await auth.signIn(email: 'dev@example.com', password: 'devpassword')
            as LibreChatSignedIn;
    final client = LibreChatHttpClient(
      server: server,
      adapter: fake,
      session: LibreChatSessionHandle(
        session: signedIn.session,
        store: InMemoryLibreChatSessionStore(),
        renew: auth.renew,
      ),
    );
    addTearDown(client.close);
    api = LibreChatApiService(client);
  });

  test('downloads a file of the signed-in account by user and file id', () async {
    fake.on(
      'GET',
      '/api/files/download/([^/]+)/([^/]+)',
      (request, match) => FakeLibreChatResponse(
        200,
        body: 'hello bytes',
        contentType: 'text/plain; charset=utf-8',
      ),
    );
    final file = await api.downloadFile('user-1', 'file-1');
    expect(String.fromCharCodes(file.bytes), 'hello bytes');
    expect(file.contentType, 'text/plain');
    expect(
      fake.requests.last.path,
      '/api/files/download/user-1/file-1',
      reason: 'the user id and the file id are both in the path',
    );
  });

  test('escapes ids and refuses a file past the limit', () async {
    fake.on(
      'GET',
      '/api/files/download/([^/]+)/([^/]+)',
      (request, match) => FakeLibreChatResponse(
        200,
        body: '0123456789',
        contentType: 'application/octet-stream',
      ),
    );
    await expectLater(
      api.downloadFile('user/1', 'file-1', maxBytes: 4),
      throwsA(isA<LibreChatApiException>()),
    );
    await api.downloadFile('user/1', 'file-1', maxBytes: 10);
    expect(
      fake.requests.last.path,
      '/api/files/download/user%2F1/file-1',
    );
  });

  test('a file the account may not read is a LibreChat error', () async {
    fake.on(
      'GET',
      '/api/files/download/([^/]+)/([^/]+)',
      (request, match) =>
          FakeLibreChatResponse.json({'message': 'File not found'}, statusCode: 404),
    );
    await expectLater(
      api.downloadFile('user-1', 'missing'),
      throwsA(isA<LibreChatApiException>()),
    );
  });

  test('bytes keep their length and no bytes means an empty file', () async {
    fake.on(
      'GET',
      '/api/files/download/([^/]+)/([^/]+)',
      (request, match) =>
          FakeLibreChatResponse(200, body: '', contentType: 'image/png'),
    );
    final file = await api.downloadFile('user-1', 'empty');
    expect(file.bytes, Uint8List(0));
    expect(file.contentType, 'image/png');
  });
}
