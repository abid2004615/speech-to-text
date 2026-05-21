"""
Whisper Speech-to-Text Web Application with Cloud Integration
Flask app with Supabase (Database) and Cloudinary (File Storage)
"""

from flask import Flask, render_template, request, jsonify, redirect, url_for, flash, session
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
import whisper
import os
import tempfile
from datetime import datetime
import threading
from dotenv import load_dotenv
import cloudinary
import cloudinary.uploader
import cloudinary.api

# Load environment variables
load_dotenv()

app = Flask(__name__)

# Configuration
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY', 'dev-secret-key-change-in-production')
app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024  # 100MB max file size
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_HTTPONLY'] = True

# Database Configuration (Supabase PostgreSQL or local SQLite)
database_url = os.getenv('DATABASE_URL', 'sqlite:///whisper_users.db')
# Fix for Heroku/Render PostgreSQL URL
if database_url.startswith('postgres://'):
    database_url = database_url.replace('postgres://', 'postgresql://', 1)
app.config['SQLALCHEMY_DATABASE_URI'] = database_url
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

# Cloudinary Configuration
cloudinary.config(
    cloud_name=os.getenv('CLOUDINARY_CLOUD_NAME', ''),
    api_key=os.getenv('CLOUDINARY_API_KEY', ''),
    api_secret=os.getenv('CLOUDINARY_API_SECRET', ''),
    secure=True
)

# Check if Cloudinary is configured
CLOUDINARY_ENABLED = bool(os.getenv('CLOUDINARY_CLOUD_NAME'))

# Initialize extensions
db = SQLAlchemy(app)
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'

# Create uploads folder for temporary files
UPLOAD_FOLDER = 'uploads'
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# Global variable to store loaded model
current_model = None
current_model_name = None
model_lock = threading.Lock()

# Allowed audio extensions
ALLOWED_EXTENSIONS = {'mp3', 'wav', 'flac', 'm4a', 'ogg', 'webm', 'mp4'}

# Database Models
class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    email = db.Column(db.String(120), unique=True, nullable=False)
    password_hash = db.Column(db.String(200), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    transcriptions = db.relationship('Transcription', backref='user', lazy=True, cascade='all, delete-orphan')
    
    def set_password(self, password):
        self.password_hash = generate_password_hash(password)
    
    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

class Transcription(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    filename = db.Column(db.String(200), nullable=False)
    text = db.Column(db.Text, nullable=False)
    language = db.Column(db.String(10))
    model_used = db.Column(db.String(20))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    duration = db.Column(db.Float)  # in seconds
    cloudinary_url = db.Column(db.String(500))  # URL to audio file in cloud
    cloudinary_public_id = db.Column(db.String(200))  # Cloudinary public ID

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

def allowed_file(filename):
    """Check if file extension is allowed"""
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def load_model(model_name):
    """Load Whisper model (cached)"""
    global current_model, current_model_name
    
    with model_lock:
        if current_model_name != model_name:
            print(f"Loading model: {model_name}")
            current_model = whisper.load_model(model_name)
            current_model_name = model_name
        return current_model

def upload_to_cloudinary(file_path, filename):
    """Upload file to Cloudinary"""
    if not CLOUDINARY_ENABLED:
        return None, None
    
    try:
        # Upload to Cloudinary
        result = cloudinary.uploader.upload(
            file_path,
            resource_type="auto",
            folder="whisper-transcriptions",
            public_id=f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{filename}",
            overwrite=True
        )
        return result['secure_url'], result['public_id']
    except Exception as e:
        print(f"Cloudinary upload error: {e}")
        return None, None

def delete_from_cloudinary(public_id):
    """Delete file from Cloudinary"""
    if not CLOUDINARY_ENABLED or not public_id:
        return
    
    try:
        cloudinary.uploader.destroy(public_id, resource_type="video")
    except Exception as e:
        print(f"Cloudinary delete error: {e}")

# Routes
@app.route('/')
def index():
    """Main page"""
    if current_user.is_authenticated:
        return render_template('dashboard_cloud.html', user=current_user)
    return render_template('login.html')

@app.route('/register', methods=['GET', 'POST'])
def register():
    """User registration"""
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    
    if request.method == 'POST':
        data = request.get_json()
        username = data.get('username')
        email = data.get('email')
        password = data.get('password')
        
        # Validation
        if not username or not email or not password:
            return jsonify({'error': 'All fields are required'}), 400
        
        if User.query.filter_by(username=username).first():
            return jsonify({'error': 'Username already exists'}), 400
        
        if User.query.filter_by(email=email).first():
            return jsonify({'error': 'Email already exists'}), 400
        
        # Create new user
        user = User(username=username, email=email)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        
        return jsonify({'success': True, 'message': 'Registration successful'})
    
    return render_template('register.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    """User login"""
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    
    if request.method == 'POST':
        data = request.get_json()
        username = data.get('username')
        password = data.get('password')
        
        user = User.query.filter_by(username=username).first()
        
        if user and user.check_password(password):
            login_user(user, remember=False)  # Session-based login
            return jsonify({'success': True, 'message': 'Login successful'})
        
        return jsonify({'error': 'Invalid username or password'}), 401
    
    return render_template('login.html')

@app.route('/logout')
@login_required
def logout():
    """User logout"""
    logout_user()
    return redirect(url_for('login'))

@app.route('/dashboard')
@login_required
def dashboard():
    """User dashboard"""
    return render_template('dashboard_cloud.html', user=current_user)

@app.route('/history')
@login_required
def history():
    """Transcription history"""
    transcriptions = Transcription.query.filter_by(user_id=current_user.id).order_by(Transcription.created_at.desc()).all()
    return render_template('history_cloud.html', transcriptions=transcriptions, cloudinary_enabled=CLOUDINARY_ENABLED)

@app.route('/api/models')
def get_models():
    """Get available Whisper models"""
    models = whisper.available_models()
    
    model_info = {
        'tiny': {'size': '72 MB', 'speed': '~10x', 'accuracy': 'Good', 'ram': '~1 GB'},
        'base': {'size': '139 MB', 'speed': '~7x', 'accuracy': 'Better', 'ram': '~1 GB'},
        'small': {'size': '244 MB', 'speed': '~4x', 'accuracy': 'High', 'ram': '~2 GB'},
        'medium': {'size': '769 MB', 'speed': '~2x', 'accuracy': 'Higher', 'ram': '~5 GB'},
        'large': {'size': '1550 MB', 'speed': '1x', 'accuracy': 'Highest', 'ram': '~10 GB'},
        'turbo': {'size': '809 MB', 'speed': '~8x', 'accuracy': 'High', 'ram': '~6 GB'},
    }
    
    result = []
    for model in models:
        base_name = model.split('.')[0].split('-')[0]
        info = model_info.get(base_name, {'size': 'N/A', 'speed': 'N/A', 'accuracy': 'N/A', 'ram': 'N/A'})
        result.append({
            'name': model,
            'info': info
        })
    
    return jsonify(result)

@app.route('/api/transcribe', methods=['POST'])
@login_required
def transcribe():
    """Transcribe audio file"""
    try:
        if 'audio' not in request.files:
            return jsonify({'error': 'No audio file provided'}), 400
        
        file = request.files['audio']
        
        if file.filename == '':
            return jsonify({'error': 'No file selected'}), 400
        
        if not allowed_file(file.filename):
            return jsonify({'error': f'Invalid file type. Allowed: {", ".join(ALLOWED_EXTENSIONS)}'}), 400
        
        model_name = request.form.get('model', 'base')
        
        # Save uploaded file temporarily
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f"{timestamp}_{file.filename}"
        filepath = os.path.join(UPLOAD_FOLDER, filename)
        file.save(filepath)
        
        # Upload to Cloudinary (if configured)
        cloudinary_url, cloudinary_public_id = upload_to_cloudinary(filepath, file.filename)
        
        # Load model and transcribe
        model = load_model(model_name)
        result = model.transcribe(filepath)
        
        # Save to database
        transcription = Transcription(
            user_id=current_user.id,
            filename=file.filename,
            text=result['text'],
            language=result['language'],
            model_used=model_name,
            duration=result['segments'][-1]['end'] if result['segments'] else 0,
            cloudinary_url=cloudinary_url,
            cloudinary_public_id=cloudinary_public_id
        )
        db.session.add(transcription)
        db.session.commit()
        
        # Prepare response
        response = {
            'success': True,
            'text': result['text'],
            'language': result['language'],
            'segments': [
                {
                    'start': seg['start'],
                    'end': seg['end'],
                    'text': seg['text']
                }
                for seg in result['segments']
            ],
            'filename': file.filename,
            'model': model_name,
            'transcription_id': transcription.id,
            'cloudinary_url': cloudinary_url,
            'cloud_storage': 'Cloudinary' if cloudinary_url else 'Local'
        }
        
        # Clean up local file
        try:
            os.remove(filepath)
        except:
            pass
        
        return jsonify(response)
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/demo')
def demo():
    """Demo transcription with sample audio"""
    try:
        model_name = request.args.get('model', 'tiny')
        demo_file = 'tests/jfk.flac'
        
        if not os.path.exists(demo_file):
            return jsonify({'error': 'Demo file not found'}), 404
        
        model = load_model(model_name)
        result = model.transcribe(demo_file)
        
        response = {
            'success': True,
            'text': result['text'],
            'language': result['language'],
            'segments': [
                {
                    'start': seg['start'],
                    'end': seg['end'],
                    'text': seg['text']
                }
                for seg in result['segments']
            ],
            'filename': 'JFK Speech (Demo)',
            'model': model_name
        }
        
        return jsonify(response)
    
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@app.route('/api/status')
def status():
    """Get system status"""
    import torch
    
    user_count = User.query.count()
    transcription_count = Transcription.query.count()
    
    # Check database type
    db_type = 'PostgreSQL (Supabase)' if 'postgresql' in app.config['SQLALCHEMY_DATABASE_URI'] else 'SQLite (Local)'
    
    return jsonify({
        'whisper_version': whisper.__version__ if hasattr(whisper, '__version__') else 'Unknown',
        'available_models': len(whisper.available_models()),
        'current_model': current_model_name,
        'cuda_available': torch.cuda.is_available(),
        'device': 'GPU' if torch.cuda.is_available() else 'CPU',
        'total_users': user_count,
        'total_transcriptions': transcription_count,
        'database': db_type,
        'cloud_storage': 'Cloudinary' if CLOUDINARY_ENABLED else 'Local',
        'cloud_enabled': CLOUDINARY_ENABLED
    })

@app.route('/api/user/stats')
@login_required
def user_stats():
    """Get user statistics"""
    transcriptions = Transcription.query.filter_by(user_id=current_user.id).all()
    
    total_duration = sum(t.duration or 0 for t in transcriptions)
    cloud_stored = sum(1 for t in transcriptions if t.cloudinary_url)
    
    return jsonify({
        'total_transcriptions': len(transcriptions),
        'total_duration': total_duration,
        'total_duration_formatted': f"{int(total_duration // 60)}m {int(total_duration % 60)}s",
        'member_since': current_user.created_at.strftime('%B %d, %Y'),
        'cloud_stored_files': cloud_stored,
        'local_stored_files': len(transcriptions) - cloud_stored
    })

@app.route('/api/transcription/<int:id>')
@login_required
def get_transcription(id):
    """Get specific transcription"""
    transcription = Transcription.query.get_or_404(id)
    
    if transcription.user_id != current_user.id:
        return jsonify({'error': 'Unauthorized'}), 403
    
    return jsonify({
        'id': transcription.id,
        'filename': transcription.filename,
        'text': transcription.text,
        'language': transcription.language,
        'model_used': transcription.model_used,
        'created_at': transcription.created_at.strftime('%Y-%m-%d %H:%M:%S'),
        'duration': transcription.duration,
        'cloudinary_url': transcription.cloudinary_url,
        'storage_type': 'Cloud' if transcription.cloudinary_url else 'Local'
    })

@app.route('/api/transcription/<int:id>/delete', methods=['DELETE'])
@login_required
def delete_transcription(id):
    """Delete transcription"""
    transcription = Transcription.query.get_or_404(id)
    
    if transcription.user_id != current_user.id:
        return jsonify({'error': 'Unauthorized'}), 403
    
    # Delete from Cloudinary if exists
    if transcription.cloudinary_public_id:
        delete_from_cloudinary(transcription.cloudinary_public_id)
    
    db.session.delete(transcription)
    db.session.commit()
    
    return jsonify({'success': True, 'message': 'Transcription deleted'})

@app.route('/cloud-info')
def cloud_info():
    """Display cloud configuration info"""
    return render_template('cloud_info.html', 
                         cloudinary_enabled=CLOUDINARY_ENABLED,
                         db_type='PostgreSQL' if 'postgresql' in app.config['SQLALCHEMY_DATABASE_URI'] else 'SQLite')

if __name__ == '__main__':
    # Create database tables
    with app.app_context():
        db.create_all()
        print("Database initialized!")
    
    print("\n" + "="*60)
    print("  🎤 WHISPER SPEECH-TO-TEXT WEB APPLICATION")
    print("  ☁️  WITH CLOUD INTEGRATION")
    print("="*60)
    print(f"\n  Database: {'PostgreSQL (Supabase)' if 'postgresql' in app.config['SQLALCHEMY_DATABASE_URI'] else 'SQLite (Local)'}")
    print(f"  Storage: {'Cloudinary' if CLOUDINARY_ENABLED else 'Local'}")
    print(f"\n  Starting server...")
    print(f"  Open your browser and go to: http://localhost:5000")
    print("\n" + "="*60 + "\n")
    
    app.run(debug=True, host='0.0.0.0', port=5000, use_reloader=False)
